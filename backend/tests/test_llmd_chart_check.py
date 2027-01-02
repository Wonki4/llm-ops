"""The developer check of a router chart: what the portal sends a chart against what the chart makes of it."""

import copy
import dataclasses
import io
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from app.services import llmd_chart_check as check
from app.services.llmd_features.model import Feature, InputField, version_tuple

# What `helm template` gives for one router, cut down to the fields the check reads.
RENDERED = """
apiVersion: v1
kind: ServiceAccount
metadata: {name: llmd-demo-router-epp}
---
apiVersion: v1
kind: ConfigMap
metadata: {name: llmd-demo-router-epp}
data:
  default-plugins.yaml: |
    kind: EndpointPickerConfig
  epp-config.yaml: |
    apiVersion: inference.networking.x-k8s.io/v1alpha1
    kind: EndpointPickerConfig
    plugins:
    - type: queue-scorer
    - {type: max-score-picker}
---
apiVersion: v1
kind: ConfigMap
metadata: {name: llmd-demo-router-envoy}
data: {envoy.yaml: "static_resources: {}"}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: llmd-demo-router-epp-sa}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: llmd-demo-router-epp-sa}
---
apiVersion: v1
kind: Service
metadata: {name: llmd-demo-router-epp}
spec:
  ports:
  - {name: grpc-ext-proc, port: 9002, protocol: TCP}
  - {name: http-metrics, port: 9090, protocol: TCP}
  - {name: http, port: 8081, protocol: TCP, targetPort: 8081}
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: llmd-demo-router-epp}
spec:
  replicas: 1
  template:
    spec:
      containers:
      - name: envoy-proxy
        image: docker.io/envoyproxy/envoy:distroless-v1.33.2
        args: [--service-node, envoy-proxy, -c, /etc/envoy/envoy.yaml]
        resources: {requests: {cpu: 4, memory: 8Gi}, limits: {memory: 16Gi}}
        volumeMounts: [{name: config, mountPath: /etc/envoy}]
      - name: epp
        image: ghcr.io/llm-d/llm-d-router-endpoint-picker:v0.9.0
        args:
        - --endpoint-selector
        - llm-d.ai/model=demo
        - --endpoint-target-ports
        - "8000"
        - --config-file
        - /config/epp-config.yaml
        - --tracing=false
        resources: {requests: {cpu: "8", memory: 8Gi}, limits: {memory: 16Gi}}
        volumeMounts: [{name: plugins-config-volume, mountPath: /config}]
      volumes:
      - {name: config, configMap: {name: llmd-demo-router-envoy}}
      - {name: plugins-config-volume, configMap: {name: llmd-demo-router-epp}}
"""

EXPECTED = check.Expected(
    release="llmd-demo-router",
    service="llmd-demo-router-epp",
    epp_image="ghcr.io/llm-d/llm-d-router-endpoint-picker:v0.9.0",
    envoy_image="docker.io/envoyproxy/envoy:distroless-v1.33.2",
    selector="llm-d.ai/model=demo",
    target_port=8000,
    config_file="epp-config.yaml",
    # The same config as the ConfigMap above, written the way the portal writes it.
    epp_config=(
        "apiVersion: inference.networking.x-k8s.io/v1alpha1\n"
        "kind: EndpointPickerConfig\n"
        "plugins:\n"
        "  - type: queue-scorer\n"
        "  - type: max-score-picker\n"
    ),
    replicas=1,
    epp_resources={"requests": {"cpu": "8", "memory": "8Gi"}, "limits": {"memory": "16Gi"}},
    proxy_resources={"requests": {"cpu": "4", "memory": "8Gi"}, "limits": {"memory": "16Gi"}},
)

ALL_CHECKS = [
    "entry_service", "images", "selector", "target_port", "epp_config",
    "config_maps", "own_names", "builtin_kinds", "cluster_wide", "replicas", "resources",
]


def _rendered() -> list[dict]:
    return [doc for doc in yaml.safe_load_all(RENDERED) if doc]


def _one(docs, kind, name=None) -> dict:
    return next(d for d in docs if d["kind"] == kind and name in (None, d["metadata"]["name"]))


def _pod(docs) -> dict:
    return _one(docs, "Deployment")["spec"]["template"]["spec"]


def _container(docs, name) -> dict:
    return next(c for c in _pod(docs)["containers"] if c["name"] == name)


def _set_arg(docs, flag, value) -> None:
    args = _container(docs, "epp")["args"]
    args[args.index(flag) + 1] = value


def _failed(findings) -> set[str]:
    return {f.check for f in findings if f.ok is False}


def test_a_render_that_matches_the_portal_passes_every_check():
    findings = check.compare(_rendered(), EXPECTED)

    assert [f.check for f in findings] == ALL_CHECKS
    assert [f.ok for f in findings] == [True] * len(ALL_CHECKS)


def test_objects_of_the_whole_cluster_are_told_and_fail_nothing():
    # Chart v1.1.0 gives each router a ClusterRole for its metrics login. Whether Argo CD may
    # make one is the project's setting, which the portal does not hold.
    docs = _rendered()
    for kind in ("ClusterRole", "ClusterRoleBinding"):
        docs.append({
            "apiVersion": "rbac.authorization.k8s.io/v1", "kind": kind,
            "metadata": {"name": "llmd-demo-router-demo-epp"},
        })

    findings = check.compare(docs, EXPECTED)

    assert _failed(findings) == set()
    told = next(f for f in findings if f.check == "cluster_wide")
    assert told.ok is None
    assert "ClusterRole llmd-demo-router-demo-epp" in told.detail
    assert "ClusterRoleBinding llmd-demo-router-demo-epp" in told.detail


# ── each way a chart can part from the portal, and the check that must say so ──────────────


def _service_renamed(docs):
    _one(docs, "Service")["metadata"]["name"] = "llmd-demo-router-gateway"


def _http_port_renamed(docs):
    _one(docs, "Service")["spec"]["ports"][2]["name"] = "web"


def _http_port_moved(docs):
    _one(docs, "Service")["spec"]["ports"][2]["port"] = 8080


def _epp_image_of_the_chart(docs):
    _container(docs, "epp")["image"] = "ghcr.io/llm-d/llm-d-router-endpoint-picker:main"


def _envoy_image_of_the_chart(docs):
    _container(docs, "envoy-proxy")["image"] = "docker.io/envoyproxy/envoy:distroless-v1.40.2"


def _image_the_release_does_not_know(docs):
    _pod(docs)["containers"].append(
        {"name": "training-server", "image": "ghcr.io/llm-d/llm-d-latency-predictor-training-server:0.9.0"}
    )


def _init_image_the_release_does_not_know(docs):
    _pod(docs)["initContainers"] = [{"name": "wait", "image": "docker.io/library/busybox:1.36"}]


def _no_proxy_container(docs):
    _pod(docs)["containers"].pop(0)


def _no_epp_container(docs):
    _pod(docs)["containers"].pop(1)


def _other_models_pods(docs):
    _set_arg(docs, "--endpoint-selector", "llm-d.ai/model=other")


def _selector_without_a_label(docs):
    args = _container(docs, "epp")["args"]
    args.remove("llm-d.ai/model=demo")


def _other_target_port(docs):
    _set_arg(docs, "--endpoint-target-ports", "8200")


def _chart_config_file(docs):
    _set_arg(docs, "--config-file", "/config/default-plugins.yaml")


def _config_map_without_the_config(docs):
    del _one(docs, "ConfigMap", "llmd-demo-router-epp")["data"]["epp-config.yaml"]


def _other_epp_config(docs):
    data = _one(docs, "ConfigMap", "llmd-demo-router-epp")["data"]
    data["epp-config.yaml"] = "kind: EndpointPickerConfig\nplugins:\n- type: random-picker\n"


def _epp_without_a_config_file(docs):
    args = _container(docs, "epp")["args"]
    del args[args.index("--config-file"):args.index("--config-file") + 2]


def _epp_volume_of_a_config_map_nobody_makes(docs):
    _pod(docs)["volumes"][1]["configMap"]["name"] = "llmd-demo-router-plugins"


def _config_mounted_elsewhere(docs):
    _container(docs, "epp")["volumeMounts"][0]["mountPath"] = "/etc/epp"


def _volume_of_a_config_map_nobody_makes(docs):
    _pod(docs)["volumes"][0]["configMap"]["name"] = "llmd-demo-router-envoy-config"


def _config_map_every_router_would_share(docs):
    _one(docs, "ConfigMap", "llmd-demo-router-envoy")["metadata"]["name"] = "envoy"
    _pod(docs)["volumes"][0]["configMap"]["name"] = "envoy"


def _object_that_needs_a_crd(docs):
    docs.append({
        "apiVersion": "inference.networking.k8s.io/v1", "kind": "InferencePool",
        "metadata": {"name": "llmd-demo-router-epp"},
    })


def _two_replicas(docs):
    _one(docs, "Deployment")["spec"]["replicas"] = 2


def _epp_size_of_the_chart(docs):
    _container(docs, "epp")["resources"]["requests"]["cpu"] = "2"


def _proxy_without_a_size(docs):
    del _container(docs, "envoy-proxy")["resources"]


@pytest.mark.parametrize(
    ("change", "failing", "says"),
    [
        (_service_renamed, {"entry_service"}, "llmd-demo-router-gateway"),
        (_http_port_renamed, {"entry_service"}, "web 8081"),
        (_http_port_moved, {"entry_service"}, "http 8080"),
        (_epp_image_of_the_chart, {"images"}, "ghcr.io/llm-d/llm-d-router-endpoint-picker:main"),
        # The proxy is known by its image, so its size cannot be read either.
        (_envoy_image_of_the_chart, {"images", "resources"}, "docker.io/envoyproxy/envoy:distroless-v1.40.2"),
        (_image_the_release_does_not_know, {"images"}, "llm-d-latency-predictor-training-server:0.9.0"),
        (_init_image_the_release_does_not_know, {"images"}, "docker.io/library/busybox:1.36"),
        (_no_proxy_container, {"images", "resources"}, f"not used: {'docker.io/envoyproxy/envoy:distroless-v1.33.2'}"),
        (_no_epp_container,
         {"images", "selector", "target_port", "epp_config", "replicas", "resources"}, "no container runs the EPP"),
        (_other_models_pods, {"selector"}, "llm-d.ai/model=other"),
        (_selector_without_a_label, {"selector"}, "no value"),
        (_other_target_port, {"target_port"}, "8200"),
        (_chart_config_file, {"epp_config"}, "default-plugins.yaml"),
        (_config_map_without_the_config, {"epp_config"}, "has no epp-config.yaml"),
        (_other_epp_config, {"epp_config"}, "differs"),
        (_epp_without_a_config_file, {"epp_config"}, "not started with --config-file"),
        (_epp_volume_of_a_config_map_nobody_makes, {"epp_config", "config_maps"}, "llmd-demo-router-plugins"),
        (_config_mounted_elsewhere, {"epp_config"}, "/config"),
        (_volume_of_a_config_map_nobody_makes, {"config_maps"}, "llmd-demo-router-envoy-config"),
        (_config_map_every_router_would_share, {"own_names"}, "ConfigMap envoy"),
        (_object_that_needs_a_crd, {"builtin_kinds"}, "InferencePool"),
        (_two_replicas, {"replicas"}, "2"),
        (_epp_size_of_the_chart, {"resources"}, "cpu"),
        (_proxy_without_a_size, {"resources"}, "envoy"),
    ],
)
def test_a_chart_that_parts_from_the_portal_fails_the_check_for_it(change, failing, says):
    docs = _rendered()
    change(docs)

    findings = check.compare(docs, EXPECTED)

    assert _failed(findings) == failing
    assert any(says in f.detail for f in findings if not f.ok)


def _flags_joined_to_their_values(docs):
    _container(docs, "epp")["args"] = [
        "--endpoint-selector=llm-d.ai/model=demo", "--endpoint-target-ports=8000",
        "--config-file=/config/epp-config.yaml",
    ]


def _replicas_left_to_kubernetes(docs):
    del _one(docs, "Deployment")["spec"]["replicas"]


@pytest.mark.parametrize("change", [_flags_joined_to_their_values, _replicas_left_to_kubernetes])
def test_another_way_to_write_the_same_thing_still_passes(change):
    docs = _rendered()
    change(docs)

    findings = check.compare(docs, EXPECTED)

    assert [f.check for f in findings] == ALL_CHECKS
    assert _failed(findings) == set()


def test_a_size_the_portal_does_not_send_is_the_charts_to_choose():
    # A P/D router sends no sizes: whatever the chart gives its containers is right.
    docs = _rendered()
    _epp_size_of_the_chart(docs)
    _proxy_without_a_size(docs)

    findings = check.compare(docs, dataclasses.replace(EXPECTED, epp_resources=None, proxy_resources=None))

    assert [f.check for f in findings] == ALL_CHECKS
    assert _failed(findings) == set()


# ── the routers the check renders: built the way a deployment builds its own ───────────────

EPP_V09 = "ghcr.io/llm-d/llm-d-router-endpoint-picker:v0.9.0"
ENVOY_V09 = "docker.io/envoyproxy/envoy:distroless-v1.33.2"


def _release(feature_set="router-v0.9", chart_version="v0.9.0", epp_image=EPP_V09, envoy_image=ENVOY_V09):
    return check.release_for(
        feature_set=feature_set, chart_version=chart_version, epp_image=epp_image, envoy_image=envoy_image,
    )


def _case(cases, name):
    return next(case for case in cases if case.name == name)


# The P/D routers, the same for both feature sets.
PD_NAMES = [
    "pd, default features", "pd, with load_balance", "pd, with prefix_cache",
    "pd, load_balance with other inputs", "pd, prefix_cache with other inputs",
    "pd, prefix_affinity with other inputs", "pd, pd_disagg with decider prefix",
    "pd, mirror images and own sizes",
]

@pytest.mark.parametrize(
    ("feature_set", "names"),
    [
        ("router-v0.9", [
            "aggregated, default features", "aggregated, with prefix_affinity",
            "aggregated, load_balance with other inputs", "aggregated, prefix_cache with other inputs",
            "aggregated, prefix_affinity with other inputs",
            "aggregated, two router replicas", "aggregated, mirror images and own sizes",
            *PD_NAMES,
        ]),
        # router-v1 adds the precise prefix cache, which only an aggregated serving can take.
        ("router-v1", [
            "aggregated, default features", "aggregated, with prefix_affinity",
            "aggregated, with precise_prefix_cache",
            "aggregated, load_balance with other inputs", "aggregated, prefix_cache with other inputs",
            "aggregated, prefix_affinity with other inputs", "aggregated, precise_prefix_cache with other inputs",
            "aggregated, two router replicas", "aggregated, mirror images and own sizes",
            *PD_NAMES,
        ]),
    ],
)
def test_every_feature_of_the_set_gets_a_router_of_its_own(feature_set, names):
    assert [case.name for case in check.cases(_release(feature_set=feature_set))] == names


def test_an_aggregated_router_is_named_and_aimed_as_its_deployment_would():
    case = _case(check.cases(_release()), "aggregated, default features")

    assert case.namespace == "llmd-chart-check"
    assert case.expected.release == "llmd-qwen-qwen3-code-603ae3f88e-router"
    assert case.expected.service == "llmd-qwen-qwen3-code-603ae3f88e-router-epp"
    assert case.expected.selector == "llm-d.ai/model=qwen-qwen3-coder-480b-a35b-instruct-fp8-603ae3f88e"
    assert case.expected.target_port == 8000
    assert (case.expected.epp_image, case.expected.envoy_image) == (EPP_V09, ENVOY_V09)
    assert case.expected.config_file == "epp-config.yaml"
    assert case.expected.replicas == 1
    assert case.expected.epp_resources == {"requests": {"cpu": "8", "memory": "8Gi"}, "limits": {"memory": "16Gi"}}
    assert case.expected.proxy_resources == {"requests": {"cpu": "4", "memory": "8Gi"}, "limits": {"memory": "16Gi"}}
    # The values are the ones the router's Application would carry: its own Envoy config name.
    router = case.values["router"]
    assert router["proxy"]["configMap"] == {"name": "llmd-qwen-qwen3-code-603ae3f88e-router-envoy"}
    assert router["modelServers"]["matchLabels"] == {
        "llm-d.ai/model": "qwen-qwen3-coder-480b-a35b-instruct-fp8-603ae3f88e"
    }


def test_the_expected_epp_config_is_the_one_the_feature_choice_renders():
    cases = check.cases(_release())

    default = yaml.safe_load(_case(cases, "aggregated, default features").expected.epp_config)
    affinity = yaml.safe_load(_case(cases, "aggregated, with prefix_affinity").expected.epp_config)

    assert default["kind"] == affinity["kind"] == "EndpointPickerConfig"
    # prefix_affinity takes the place of prefix_cache, which it cannot be combined with.
    assert "prefix-cache-affinity-filter" not in {plugin["type"] for plugin in default["plugins"]}
    assert "prefix-cache-affinity-filter" in {plugin["type"] for plugin in affinity["plugins"]}


def _feature(*fields):
    return Feature(key="demo", label_key="llmd.feature.demo", modes=frozenset({"aggregated"}), fields=fields)


def test_inputs_are_moved_off_what_the_defaults_render():
    feature = _feature(
        InputField("weight", "int", 2, minimum=0, omit_when=1),
        InputField("tokens", "int", 0, minimum=0, omit_when=0),
        # No default: any allowed value other than the least one.
        InputField("throughput", "int", None, minimum=1, required=True),
        # At the top of its range: the only way is down.
        InputField("level", "int", 5, minimum=0, maximum=5),
        InputField("threshold", "float", 0.8, minimum=0, maximum=1, omit_when=0.8),
        InputField("share", "float", 0.0, minimum=0, maximum=1),
        InputField("lru", "bool", False),
    )

    assert check.input_sets(feature) == [(
        "with other inputs",
        {"weight": 3, "tokens": 1, "throughput": 2, "level": 4, "threshold": 0.4, "share": 0.5, "lru": True},
    )]


def test_each_choice_the_default_does_not_take_gets_a_set_of_its_own():
    feature = _feature(
        InputField("decider", "choice", "always", choices=("always", "prefix", "length")),
        InputField("tokens", "int", 0, minimum=0, omit_when=0),
    )

    assert check.input_sets(feature) == [
        ("with decider prefix", {"tokens": 1, "decider": "prefix"}),
        ("with decider length", {"tokens": 1, "decider": "length"}),
    ]


def test_a_feature_without_inputs_has_none_to_move():
    assert check.input_sets(_feature()) == []


def _plugin(case, plugin_type):
    config = yaml.safe_load(case.expected.epp_config)
    return next((plugin for plugin in config["plugins"] if plugin["type"] == plugin_type), None)


def _profile_entry(case, plugin_type):
    config = yaml.safe_load(case.expected.epp_config)
    return next(
        entry for profile in config["schedulingProfiles"] for entry in profile["plugins"]
        if entry["pluginRef"] == plugin_type
    )


def test_what_the_default_inputs_leave_out_of_the_epp_config_is_rendered_by_a_router():
    cases = check.cases(_release())

    # A plugin only a switch brings in.
    assert _plugin(_case(cases, "aggregated, default features"), "no-hit-lru-scorer") is None
    assert _plugin(_case(cases, "aggregated, prefix_cache with other inputs"), "no-hit-lru-scorer") is not None
    # A plugin only another choice brings in, with the parameter only it has.
    decider = _plugin(_case(cases, "pd, pd_disagg with decider prefix"), "prefix-based-pd-decider")
    assert decider["parameters"] == {"nonCachedTokens": 1}
    # A parameter and a weight the defaults do not write.
    affinity = _plugin(_case(cases, "aggregated, prefix_affinity with other inputs"), "prefix-cache-affinity-filter")
    assert affinity["parameters"] == {"peakPrefillThroughput": 2, "affinityThreshold": 0.4}
    assert _profile_entry(_case(cases, "pd, pd_disagg with decider prefix"), "active-request-scorer")["weight"] == 2


def test_one_router_of_each_mode_is_sent_what_no_chart_defaults_to():
    cases = check.cases(_release())
    sizes = (
        {"requests": {"cpu": "3", "memory": "5Gi"}, "limits": {"memory": "6Gi"}},
        {"requests": {"cpu": "1", "memory": "2Gi"}, "limits": {"memory": "3Gi"}},
    )
    epp_image = "mirror.example:5000/ghcr.io/llm-d/llm-d-router-endpoint-picker:v0.9.0-mirror"
    envoy_image = "mirror.example:5000/docker.io/envoyproxy/envoy:distroless-v1.33.2-mirror"

    for mode in ("aggregated", "pd"):
        case = _case(cases, f"{mode}, mirror images and own sizes")
        assert (case.expected.epp_image, case.expected.envoy_image) == (epp_image, envoy_image)
        assert (case.expected.epp_resources, case.expected.proxy_resources) == sizes
        router = case.values["router"]
        assert router["epp"]["image"]["registry"] == "mirror.example:5000"
        assert router["epp"]["image"]["repository"] == "ghcr.io/llm-d/llm-d-router-endpoint-picker"
        assert router["epp"]["image"]["tag"] == "v0.9.0-mirror"
        assert router["proxy"]["presets"]["envoy"]["image"] == envoy_image
        assert (router["epp"]["resources"], router["proxy"]["resources"]) == sizes
        # No such image exists, so there is no EPP to start.
        assert "made-up" in case.skip_epp

    assert [case.name for case in cases if case.skip_epp] == [
        "aggregated, mirror images and own sizes", "pd, mirror images and own sizes",
    ]


def test_a_pd_router_is_named_after_its_stack_and_reads_the_pd_config():
    case = _case(check.cases(_release()), "pd, default features")

    assert case.expected.release == "llmd-qwen-qwen3-coder-480b-a3-059edc79ad"
    assert case.expected.service == "llmd-qwen-qwen3-coder-480b-a3-059edc79ad-epp"
    assert case.expected.selector == "llm-d.ai/model=qwen-qwen3-coder-480b-a35b-instruct-fp8-603ae3f88e"
    assert case.expected.config_file == "pd-config.yaml"
    assert case.expected.target_port == 8000
    # A P/D router sends no sizes.
    assert (case.expected.epp_resources, case.expected.proxy_resources) == (None, None)


def test_two_router_replicas_are_asked_of_the_chart():
    case = _case(check.cases(_release(feature_set="router-v1", chart_version="v1.1.0")),
                 "aggregated, two router replicas")

    assert case.expected.replicas == 2
    assert case.values["router"]["epp"]["replicas"] == 2
    # router-v1 runs its replicas all active.
    assert case.values["router"]["epp"]["haMode"] == "all-active"


@pytest.mark.parametrize(
    ("epp_image", "registry", "repository", "tag"),
    [
        (EPP_V09, "ghcr.io", "llm-d/llm-d-router-endpoint-picker", "v0.9.0"),
        # A mirror with a port: the tag is what follows the last colon of the last part.
        ("mirror.local:5000/llm-d/epp:v1.1.0", "mirror.local:5000", "llm-d/epp", "v1.1.0"),
    ],
)
def test_a_release_is_made_from_the_image_names_a_person_types(epp_image, registry, repository, tag):
    release = _release(epp_image=epp_image, envoy_image="mirror.local:5000/envoyproxy/envoy:distroless-v1.40.2")

    assert (release.epp_registry, release.epp_repository, release.epp_tag) == (registry, repository, tag)
    assert release.envoy_repository == "mirror.local:5000/envoyproxy/envoy"
    assert release.envoy_tag == "distroless-v1.40.2"
    assert (release.feature_set, release.chart_version) == ("router-v0.9", "v0.9.0")


@pytest.mark.parametrize(
    ("images", "message"),
    [
        ({"epp_image": "ghcr.io/llm-d/llm-d-router-endpoint-picker"}, "needs a tag"),
        ({"epp_image": "mirror.local:5000/llm-d/epp"}, "needs a tag"),
        ({"epp_image": "epp:v1.1.0"}, "registry"),
        ({"envoy_image": "docker.io/envoyproxy/envoy"}, "needs a tag"),
    ],
)
def test_an_image_name_the_release_cannot_hold_is_refused(images, message):
    with pytest.raises(ValueError, match=message):
        _release(**images)


def test_a_feature_set_the_portal_does_not_have_is_refused():
    with pytest.raises(ValueError, match="router-v2"):
        _release(feature_set="router-v2")


# ── running it: helm renders, the EPP of the release reads its config ──────────────────────

CASE = check.Case(
    name="aggregated, default features", namespace="demo",
    values={"router": {"epp": {"replicas": 1, "pluginsCustomConfig": {"epp-config.yaml": "kind: X\nplugins: []\n"}}}},
    expected=EXPECTED,
)
DOCKER = ["docker", "run", "--rm", "--pull", "never", "--network", "none", EPP_V09]
HELP_WITH_CHECK_MODE = "Usage of /epp:\n      --config-text string\n      --validate-config\n"
HELP_WITHOUT_CHECK_MODE = "Usage of /epp:\n      --config-text string\n"


class _Programs:
    """Stands in for helm and docker: answers each command from what the test gives it and
    keeps what was run. An answer is (exit code, stdout, stderr)."""

    def __init__(self, helm=(0, RENDERED, ""), probe=(0, "", HELP_WITH_CHECK_MODE),
                 validate=(0, "", '{"msg":"Configuration is valid"}\n'), missing=()):
        self.answers = {"helm": helm, "probe": probe, "validate": validate}
        self.missing = missing
        self.commands: list[list[str]] = []
        self.values_sent = None

    def __call__(self, command, **kwargs):
        if command[0] in self.missing:
            raise FileNotFoundError(command[0])
        self.commands.append(command)
        if command[0] == "helm":
            self.values_sent = yaml.safe_load(Path(command[command.index("--values") + 1]).read_text())
            which = "helm"
        else:
            which = "probe" if command[-1] == "--help" else "validate"
        code, out, err = self.answers[which]
        return subprocess.CompletedProcess(command, code, out, err)


def _run(tmp_path, programs, **options):
    options = {"chart": "/charts/router.tgz", "chart_version": "v0.9.0", **options}
    return check.run_case(CASE, workdir=tmp_path, run=programs, **options)


def test_a_router_is_rendered_with_its_values_and_its_epp_is_asked_to_read_the_config(tmp_path):
    programs = _Programs()

    result = _run(tmp_path, programs)

    folder = tmp_path / "aggregated-default-features"
    config = _one(_rendered(), "ConfigMap", "llmd-demo-router-epp")["data"]["epp-config.yaml"]
    assert programs.commands == [
        ["helm", "template", "llmd-demo-router", "/charts/router.tgz", "--namespace", "demo",
         "--values", str(folder / "values.yaml"), "--include-crds"],
        [*DOCKER, "--help"],
        # The chart's own flags, with the config the pod would mount handed over as text.
        [*DOCKER, "--endpoint-selector", "llm-d.ai/model=demo", "--endpoint-target-ports", "8000",
         "--tracing=false", f"--config-text={config}", "--validate-config"],
    ]
    assert programs.values_sent == CASE.values
    assert (folder / "rendered.yaml").read_text() == RENDERED
    assert [f.check for f in result.findings] == [*ALL_CHECKS, "epp_accepts"]
    assert result.ok and result.error is None and result.note is None


@pytest.mark.parametrize(
    ("options", "extra"),
    [
        ({"chart": "oci://ghcr.io/llm-d/charts/llm-d-router-standalone", "chart_version": "v1.1.0"},
         ["--version", "v1.1.0"]),
        ({"kube_version": "1.31"}, ["--kube-version", "1.31"]),
    ],
)
def test_helm_is_told_the_chart_version_of_a_registry_and_the_cluster_version(tmp_path, options, extra):
    programs = _Programs()

    _run(tmp_path, programs, **options)

    assert programs.commands[0][-len(extra):] == extra


def test_a_chart_that_refuses_the_values_is_reported_in_helms_words(tmp_path):
    refusal = "Error: execution error at (router/templates/epp.yaml:3:4): modelServers.matchLabels is required\n"
    programs = _Programs(helm=(1, "", refusal))

    result = _run(tmp_path, programs)

    assert not result.ok
    assert "modelServers.matchLabels is required" in result.error
    assert result.findings == []
    assert [command[0] for command in programs.commands] == ["helm"]


VALID_LOG = (
    '{"severity_text":"INFO","logger":"setup","caller":"runner/runner.go:329","body":"Configuration is valid",'
    '"service.name":"llm-d-epp","severity_number":9}\n'
    '{"severity_text":"DEBUG","caller":"plugin/plugin_state.go:236","body":"Shutting down plugin state cleanup",'
    '"service.name":"llm-d-epp","severity_number":5}\n'
)
INVALID_LOG = (
    '{"severity_text":"ERROR","logger":"setup","caller":"runner/runner.go:326","body":"Configuration is invalid",'
    '"service.name":"llm-d-epp","error":"failed to load the configuration - configuration validation failed: '
    "plugin type 'no-such-scorer' is not registered\","
    '"severity_number":17,"stacktrace":"github.com/llm-d/llm-d-router/cmd/epp/runner.(*Runner).Run\\n\\tmain.go:1"}\n'
)


@pytest.mark.parametrize(
    ("answer", "ok", "detail"),
    [
        # The verdict is not always the last line the EPP writes.
        ((0, "", VALID_LOG), True, "Configuration is valid"),
        ((1, "", INVALID_LOG), False,
         "Configuration is invalid: failed to load the configuration - configuration validation failed: "
         "plugin type 'no-such-scorer' is not registered"),
        # An EPP that stops before it judges: its last words.
        ((2, "", "unknown flag: --endpoint-selector\nUsage of /app/epp:\npanic: boom\n"), False, "panic: boom"),
    ],
)
def test_the_epps_verdict_is_shown_in_its_own_words(tmp_path, answer, ok, detail):
    result = _run(tmp_path, _Programs(validate=answer))

    assert (result.findings[-1].check, result.findings[-1].ok) == ("epp_accepts", ok)
    assert result.findings[-1].detail == detail


def test_a_config_the_epp_refuses_fails_the_router(tmp_path):
    log = '{"msg":"starting"}\n{"msg":"Configuration is invalid","error":"unknown plugin type latency-scorer"}\n'
    programs = _Programs(validate=(1, "", log))

    result = _run(tmp_path, programs)

    assert _failed(result.findings) == {"epp_accepts"}
    assert "unknown plugin type latency-scorer" in result.findings[-1].detail
    assert not result.ok


@pytest.mark.parametrize(
    ("programs", "options", "note", "docker_runs"),
    [
        # An EPP older than v1.1.0 has no check mode.
        (_Programs(probe=(0, "", HELP_WITHOUT_CHECK_MODE)), {}, "--validate-config", 1),
        # Docker does not fetch the image: it says so and the check goes on without it.
        (_Programs(probe=(125, "", "docker: Error response from daemon: No such image: x\n")), {},
         "No such image", 1),
        (_Programs(missing=("docker",)), {}, "docker is not installed", 0),
        (_Programs(), {"epp_check": False}, "not asked for", 0),
    ],
)
def test_the_epp_is_left_out_with_a_note_when_it_cannot_be_asked(tmp_path, programs, options, note, docker_runs):
    result = _run(tmp_path, programs, **options)

    assert [f.check for f in result.findings] == ALL_CHECKS
    assert note in result.note
    assert result.ok
    assert len([command for command in programs.commands if command[0] == "docker"]) == docker_runs


def test_the_config_file_flag_is_left_out_however_the_chart_writes_it(tmp_path):
    rendered = RENDERED.replace(
        "        - --config-file\n        - /config/epp-config.yaml\n        - --tracing=false\n",
        "        - --config-file=/config/epp-config.yaml\n        - --tracing\n",
    )
    assert rendered != RENDERED
    programs = _Programs(helm=(0, rendered, ""))

    result = _run(tmp_path, programs)

    flags = programs.commands[-1][len(DOCKER):]
    assert flags[:5] == ["--endpoint-selector", "llm-d.ai/model=demo", "--endpoint-target-ports", "8000",
                         "--tracing=false"]
    assert flags[5].startswith("--config-text=") and flags[6:] == ["--validate-config"]
    assert result.ok


def test_a_router_of_a_made_up_image_is_rendered_and_its_epp_left_alone(tmp_path):
    programs = _Programs()
    case = dataclasses.replace(CASE, skip_epp="a made-up image: nothing to start")

    result = check.run_case(case, chart="/charts/router.tgz", chart_version="v0.9.0", workdir=tmp_path, run=programs)

    assert [command[0] for command in programs.commands] == ["helm"]
    assert [f.check for f in result.findings] == ALL_CHECKS
    assert result.note == "a made-up image: nothing to start"
    assert result.ok


def test_the_epp_is_not_asked_about_a_config_the_chart_did_not_mount(tmp_path):
    rendered = RENDERED.replace("- /config/epp-config.yaml", "- /config/default-plugins.yaml")
    programs = _Programs(helm=(0, rendered, ""))

    result = _run(tmp_path, programs)

    assert _failed(result.findings) == {"epp_config"}
    assert [command[0] for command in programs.commands] == ["helm"]


# ── the command line ───────────────────────────────────────────────────────────────────────

ARGS = [
    "--chart", "/charts/router.tgz", "--chart-version", "v0.9.0", "--feature-set", "router-v0.9",
    "--epp-image", EPP_V09, "--envoy-image", ENVOY_V09,
]


def _main(args, programs, tmp_path):
    out = io.StringIO()
    code = check.main([*args, "--keep", str(tmp_path)], run=programs, out=out)
    return code, out.getvalue()


def test_the_command_renders_every_router_of_the_release_and_fails_when_one_does(tmp_path):
    # The render above is of another router, so none of the release's routers matches it.
    programs = _Programs()

    code, text = _main(ARGS, programs, tmp_path)

    assert code == 1
    assert [command[2] for command in programs.commands if command[0] == "helm"] == [
        *["llmd-qwen-qwen3-code-603ae3f88e-router"] * 7, *["llmd-qwen-qwen3-coder-480b-a3-059edc79ad"] * 8,
    ]
    for name in ("aggregated, default features", "aggregated, with prefix_affinity", "pd, with prefix_cache"):
        assert name in text
    assert "no Service llmd-qwen-qwen3-code-603ae3f88e-router-epp" in text
    assert "15 of 15 routers fail" in text
    assert f"values and rendered objects: {tmp_path}" in text
    assert (tmp_path / "pd-with-prefix-cache" / "values.yaml").exists()


def test_the_commands_options_reach_helm_and_keep_the_epp_out(tmp_path):
    programs = _Programs()
    out = io.StringIO()

    check.main([*ARGS, "--skip-epp", "--kube-version", "1.31"], run=programs, out=out)

    assert {command[0] for command in programs.commands} == {"helm"}
    assert all(command[-2:] == ["--kube-version", "1.31"] for command in programs.commands)
    assert "not asked for" in out.getvalue()
    # Without --keep the values and the render go with the run.
    values_file = Path(programs.commands[0][programs.commands[0].index("--values") + 1])
    assert not values_file.exists()
    assert "values and rendered objects" not in out.getvalue()


def test_the_report_marks_each_check_and_counts_the_routers():
    passing = check.Result(
        CASE, None,
        [check.Finding("entry_service", True, "llmd-demo-router-epp: http 8081"),
         check.Finding("cluster_wide", None, "ClusterRole llmd-demo-router-demo-epp")],
        "this EPP image has no --validate-config",
    )
    failing = check.Result(
        dataclasses.replace(CASE, name="pd, default features"), None,
        [check.Finding("own_names", False, "not named after llmd-demo-router: ConfigMap envoy")], None,
    )
    refused = check.Result(dataclasses.replace(CASE, name="pd, with prefix_cache"), "Error: bad values", [], None)

    text = check.report([passing, failing, refused])

    lines = text.splitlines()
    assert any(line.split()[:1] == ["ok"] and "llmd-demo-router-epp: http 8081" in line for line in lines)
    assert any(line.split()[:1] == ["FAIL"] and "ConfigMap envoy" in line for line in lines)
    assert any(line.split()[:1] == ["FAIL"] and "Error: bad values" in line for line in lines)
    assert any(line.split()[:1] == ["skip"] and "--validate-config" in line for line in lines)
    assert any(line.split()[:1] == ["note"] and "ClusterRole llmd-demo-router-demo-epp" in line for line in lines)
    assert "2 of 3 routers fail" in text
    assert check.exit_code([passing]) == 0
    assert check.exit_code([passing, failing]) == 1
    assert check.exit_code([refused]) == 1


@pytest.mark.parametrize(
    ("args", "programs", "message"),
    [
        (ARGS, _Programs(missing=("helm",)), "helm is not installed"),
        ([*ARGS[:-1], "docker.io/envoyproxy/envoy"], _Programs(), "needs a tag"),
    ],
)
def test_the_command_says_what_it_cannot_start_with(args, programs, message, tmp_path):
    code, text = _main(args, programs, tmp_path)

    assert code == 2
    assert message in text


# ── against a real chart, when the developer names one ─────────────────────────────────────


@pytest.mark.skipif(
    not (os.environ.get("LLMD_CHART_CHECK_ARGS") and shutil.which("helm")),
    reason="set LLMD_CHART_CHECK_ARGS to the check's own arguments (and install helm) to render a real chart",
)
def test_the_real_chart_takes_the_portals_default_router_and_a_broken_one_is_caught(tmp_path):
    options = check.parse_args(shlex.split(os.environ["LLMD_CHART_CHECK_ARGS"]))
    release = check.release_for(
        feature_set=options.feature_set, chart_version=options.chart_version,
        epp_image=options.epp_image, envoy_image=options.envoy_image,
    )
    case = _case(check.cases(release), "aggregated, default features")
    run = {"chart": options.chart, "chart_version": options.chart_version, "epp_check": False, "workdir": tmp_path}

    result = check.run_case(case, **run)

    assert result.error is None
    assert _failed(result.findings) == set()

    # The same router without the label of its model's pods: helm or the comparison must object.
    broken = copy.deepcopy(case.values)
    del broken["router"]["modelServers"]["matchLabels"]
    assert not check.run_case(dataclasses.replace(case, name="broken", values=broken), **run).ok


# ── a feature that adds chart values and needs images of its own (tests/llmd_trial.py) ─────

EPP_V11 = "ghcr.io/llm-d/llm-d-router-endpoint-picker:v1.1.0"
ENVOY_V11 = "docker.io/envoyproxy/envoy:distroless-v1.40.2"
TRAIN = "ghcr.io/llm-d/llm-d-latency-predictor-training-server:v1.1.0"
PREDICT = "ghcr.io/llm-d/llm-d-latency-predictor-prediction-server:v1.1.0"
BOTH = {"latency_training": TRAIN, "latency_prediction": PREDICT}
TRAIN_MIRRORED = "mirror.example:5000/ghcr.io/llm-d/llm-d-latency-predictor-training-server:v1.1.0-mirror"
PREDICT_MIRRORED = "mirror.example:5000/ghcr.io/llm-d/llm-d-latency-predictor-prediction-server:v1.1.0-mirror"
TODAYS_V1_NAMES = [
    "aggregated, default features", "aggregated, with prefix_affinity", "aggregated, with precise_prefix_cache",
    "aggregated, load_balance with other inputs", "aggregated, prefix_cache with other inputs",
    "aggregated, prefix_affinity with other inputs", "aggregated, precise_prefix_cache with other inputs",
    "aggregated, two router replicas", "aggregated, mirror images and own sizes",
    *PD_NAMES,
]
NO_TRAINING_IMAGE = "the release has no image 'latency_training'"


def _release_v11(extra_images=None, chart_version="v1.1.0"):
    return check.release_for(
        feature_set="router-v1", chart_version=chart_version, epp_image=EPP_V11, envoy_image=ENVOY_V11,
        extra_images=extra_images,
    )


def test_an_extra_image_is_split_like_the_epp_image(llmd_trial):
    assert _release_v11(BOTH).extra_images == {
        "latency_training": {
            "registry": "ghcr.io", "repository": "llm-d/llm-d-latency-predictor-training-server", "tag": "v1.1.0",
        },
        "latency_prediction": {
            "registry": "ghcr.io", "repository": "llm-d/llm-d-latency-predictor-prediction-server", "tag": "v1.1.0",
        },
    }
    assert _release_v11().extra_images == {}


@pytest.mark.parametrize(
    ("extra_images", "message"),
    [
        ({"nope": TRAIN}, "has no image 'nope'"),
        ({"latency_training": "ghcr.io/llm-d/llm-d-latency-predictor-training-server"}, "needs a tag"),
        ({"latency_training": "training-server:v1.1.0"}, "needs a registry"),
    ],
)
def test_an_extra_image_the_release_cannot_hold_is_refused(llmd_trial, extra_images, message):
    with pytest.raises(ValueError, match=message):
        _release_v11(extra_images)


def test_a_feature_with_images_gets_a_router_and_a_mirror_router(llmd_trial):
    assert [case.name for case in check.cases(_release_v11(BOTH))] == [
        "aggregated, default features", "aggregated, with prefix_affinity", "aggregated, with precise_prefix_cache",
        "aggregated, with predicted_latency",
        "aggregated, load_balance with other inputs", "aggregated, prefix_cache with other inputs",
        "aggregated, prefix_affinity with other inputs", "aggregated, precise_prefix_cache with other inputs",
        "aggregated, two router replicas", "aggregated, mirror images and own sizes",
        "aggregated, mirror images and own sizes, with predicted_latency",
        *PD_NAMES,
    ]


def test_the_router_of_the_feature_expects_its_images(llmd_trial):
    cases = check.cases(_release_v11(BOTH))

    case = _case(cases, "aggregated, with predicted_latency")
    assert case.expected.extra_images == (TRAIN, PREDICT)
    assert case.values["router"]["latencyPredictor"]["enabled"] is True
    assert case.skip_epp is None
    # What it cannot be combined with is out, so the config is the feature's own.
    assert "predicted-latency-producer" in case.expected.epp_config
    assert "queue-scorer" not in case.expected.epp_config

    mirror = _case(cases, "aggregated, mirror images and own sizes, with predicted_latency")
    assert mirror.expected.extra_images == (TRAIN_MIRRORED, PREDICT_MIRRORED)
    assert mirror.values["router"]["latencyPredictor"]["trainingServer"]["image"] == {
        "registry": "mirror.example:5000", "repository": "ghcr.io/llm-d/llm-d-latency-predictor-training-server",
        "tag": "v1.1.0-mirror", "pullPolicy": "IfNotPresent",
    }
    assert mirror.expected.epp_resources == {"requests": {"cpu": "3", "memory": "5Gi"}, "limits": {"memory": "6Gi"}}
    assert "made-up" in mirror.skip_epp

    # A router without the feature uses none of them, and that is no failure.
    assert _case(cases, "aggregated, default features").expected.extra_images == ()
    assert _case(cases, "aggregated, mirror images and own sizes").expected.extra_images == ()


def _with_training_server(docs):
    _pod(docs)["containers"].append({"name": "training-server", "image": TRAIN})
    return docs


def test_an_extra_image_of_the_release_may_run_and_one_that_does_not_run_fails():
    with_it = dataclasses.replace(EXPECTED, extra_images=(TRAIN,))

    ran = {f.check: f for f in check.compare(_with_training_server(_rendered()), with_it)}["images"]
    assert ran.ok is True and TRAIN in ran.detail

    outside = {f.check: f for f in check.compare(_with_training_server(_rendered()), EXPECTED)}["images"]
    assert (outside.ok, outside.detail) == (False, f"not in the release: {TRAIN}")

    unused = {f.check: f for f in check.compare(_rendered(), with_it)}["images"]
    assert (unused.ok, unused.detail) == (False, f"not used: {TRAIN}")


def test_a_feature_the_release_cannot_take_gets_no_router(llmd_trial):
    without = _release_v11()
    assert check.unavailable(without) == {"predicted_latency": NO_TRAINING_IMAGE}
    assert [case.name for case in check.cases(without)] == TODAYS_V1_NAMES

    one = _release_v11({"latency_training": TRAIN})
    assert check.unavailable(one) == {"predicted_latency": "the release has no image 'latency_prediction'"}

    old = _release_v11(BOTH, chart_version="v1.0.0")
    assert check.unavailable(old) == {"predicted_latency": "needs chart version v1.1.0 or newer"}
    assert [case.name for case in check.cases(old)] == TODAYS_V1_NAMES

    assert check.unavailable(_release_v11(BOTH)) == {}


def test_a_release_of_today_can_take_every_feature_of_its_set():
    assert check.unavailable(_release()) == {}
    assert check.unavailable(_release("router-v1", "v1.0.0", EPP_V11, ENVOY_V11)) == {}


def test_the_report_tells_which_feature_was_not_rendered():
    lines = check.report([], {"predicted_latency": NO_TRAINING_IMAGE}).splitlines()
    assert lines[-2:] == [f"not rendered: predicted_latency, {NO_TRAINING_IMAGE}", "all 0 routers pass"]
    assert "not rendered" not in check.report([])


ARGS_V11 = [
    "--chart", "/charts/router.tgz", "--chart-version", "v1.1.0", "--feature-set", "router-v1",
    "--epp-image", EPP_V11, "--envoy-image", ENVOY_V11,
]
IMAGE_ARGS = ["--image", f"latency_training={TRAIN}", "--image", f"latency_prediction={PREDICT}"]


def test_the_command_takes_the_extra_images_of_the_release(tmp_path, llmd_trial):
    programs = _Programs()

    _, text = _main([*ARGS_V11, *IMAGE_ARGS], programs, tmp_path)

    assert len([command for command in programs.commands if command[0] == "helm"]) == 19
    assert "aggregated, mirror images and own sizes, with predicted_latency" in text
    assert "not rendered" not in text
    sent = yaml.safe_load((tmp_path / "aggregated-with-predicted-latency" / "values.yaml").read_text())
    assert sent["router"]["latencyPredictor"]["trainingServer"]["image"]["tag"] == "v1.1.0"


def test_the_command_tells_which_feature_the_release_cannot_take(tmp_path, llmd_trial):
    programs = _Programs()

    _, text = _main(ARGS_V11, programs, tmp_path)

    assert len([command for command in programs.commands if command[0] == "helm"]) == 17
    assert f"not rendered: predicted_latency, {NO_TRAINING_IMAGE}" in text


@pytest.mark.parametrize(
    ("image", "message"),
    [
        ("nonsense", "--image nonsense must be NAME=IMAGE"),
        (f"nope={TRAIN}", "has no image 'nope'"),
        ("latency_training=", "must be NAME=IMAGE"),
    ],
)
def test_the_command_refuses_an_extra_image_it_cannot_read(tmp_path, llmd_trial, image, message):
    programs = _Programs()

    code, text = _main([*ARGS_V11, "--image", image], programs, tmp_path)

    assert code == 2
    assert message in text
    assert programs.commands == []


def test_a_feature_set_without_image_slots_takes_no_extra_image(tmp_path):
    code, text = _main([*ARGS_V11, "--image", f"latency_training={TRAIN}"], _Programs(), tmp_path)

    assert code == 2
    assert "has no image 'latency_training'" in text


@pytest.mark.skipif(
    not (os.environ.get("LLMD_CHART_CHECK_ARGS") and shutil.which("helm")),
    reason="set LLMD_CHART_CHECK_ARGS to the check's own arguments (and install helm) to render a real chart",
)
def test_the_real_chart_takes_a_feature_with_values_and_images(tmp_path, llmd_trial):
    """The trial feature switches on the chart's own latency predictor: the chart must add the two
    containers with the release's images, and the release's EPP must accept the config."""
    options = check.parse_args(shlex.split(os.environ["LLMD_CHART_CHECK_ARGS"]))
    if options.feature_set != "router-v1" or version_tuple(options.chart_version) < (1, 1, 0):
        pytest.skip("the trial feature needs the router-v1 feature set and chart v1.1.0 or newer")
    release = check.release_for(
        feature_set=options.feature_set, chart_version=options.chart_version,
        epp_image=options.epp_image, envoy_image=options.envoy_image, extra_images=BOTH,
    )
    cases = check.cases(release)
    run = {"chart": options.chart, "chart_version": options.chart_version, "workdir": tmp_path}

    for name in (
        "aggregated, with predicted_latency", "aggregated, mirror images and own sizes, with predicted_latency",
    ):
        result = check.run_case(_case(cases, name), **run)

        assert result.error is None, name
        assert _failed(result.findings) == set(), (name, [f for f in result.findings if f.ok is False])
        if result.note is None:  # the EPP image is in Docker and was asked
            assert {f.check: f.ok for f in result.findings}["epp_accepts"] is True, name
