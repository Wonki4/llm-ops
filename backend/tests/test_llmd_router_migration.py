"""Migration 074: recipe and deployment routers move to features and llm-d releases.

The migration is pure where it can be; these tests load its file directly. The app code is
only used here to cross-check: converted routers must pass ``normalize_router`` and render,
and the model manifests ``build_all`` renders must not change.
"""

import copy
import importlib.util
import logging
import os
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from app.services import llmd_features, llmd_releases, llmd_render
from app.services.model_deployment_manifests import build_all
from tests.test_pd_serving import _dep

VERSIONS = Path(__file__).parents[1] / "migrations/versions"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"m_{name.split('_')[0]}", VERSIONS / name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


m = _load("074_llmd_router_backfill.py")
m073 = _load("073_llmd_releases.py")

# What /api/admin/serving-recipes/router-defaults returned at b0bfdae for each mode
# (pd_router.default_values_yaml() and pd_router.dump_values(aggregated_router.defaults())),
# with no APP_LLMD_* settings. Printed from that commit's code and pinned here.
DEFAULT_PD_VALUES_YAML = """\
# llm-d router chart values, used as written. {{model_name}} = the model name entered at deploy.
# Left out, router.epp.image is the portal default. router.modelServers.matchLabels always
# gets llm-d.ai/model: <model name> from the portal, so the router picks only its own pods.
router:
  epp:
    replicas: 1
    pluginsConfigFile: pd-config.yaml
    pluginsCustomConfig:
      pd-config.yaml: |
        apiVersion: llm-d.ai/v1alpha1
        kind: EndpointPickerConfig
        plugins:
        - type: always-disagg-pd-decider
        - type: disagg-profile-handler
          parameters:
            deciders:
              prefill: always-disagg-pd-decider
        - type: prefill-filter
        - type: decode-filter
        - type: approx-prefix-cache-producer
          parameters:
            maxPrefixTokensToMatch: 131072
        - type: inflight-load-producer
        - type: prefix-cache-affinity-filter
          parameters:
            peakPrefillThroughput: 33821
        - type: token-load-scorer
        - type: active-request-scorer
        - type: max-score-picker
        schedulingProfiles:
        - name: prefill
          plugins:
          - pluginRef: prefill-filter
          - pluginRef: prefix-cache-affinity-filter
          - pluginRef: token-load-scorer
          - pluginRef: max-score-picker
        - name: decode
          plugins:
          - pluginRef: decode-filter
          - pluginRef: active-request-scorer
          - pluginRef: max-score-picker
  modelServers:
    type: vllm
    targetPorts:
    - number: 8000
  inferencePool:
    create: false
"""

DEFAULT_AGG_VALUES_YAML = """\
router:
  epp:
    replicas: 1
    image:
      registry: ghcr.io/llm-d
      repository: llm-d-router-endpoint-picker
      tag: v1.0.0
      pullPolicy: IfNotPresent
    haMode: all-active
    resources:
      requests:
        cpu: '8'
        memory: 8Gi
      limits:
        memory: 16Gi
  modelServers:
    matchLabels: {}
  inferencePool:
    create: false
  proxy:
    enabled: true
    proxyType: envoy
    mode: sidecar
    presets:
      envoy:
        image: docker.io/envoyproxy/envoy:distroless-v1.33.2
    resources:
      requests:
        cpu: '4'
        memory: 8Gi
      limits:
        memory: 16Gi
"""

# pd_serving.SIDECAR_ARGS at b0bfdae and today; the router-v1 default args.
SIDECAR_ARGS = ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-proxy=false"]
V1_ARGS = ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-serving=false"]
ENV_SIDECAR = "ghcr.io/llm-d/llm-d-router-disagg-sidecar:main"

MIRROR_TEXT = (
    "router:\n  epp:\n    image: {registry: mirror, repository: epp, tag: v1.0.0}\n"
    "  proxy:\n    presets: {envoy: {image: mirror/envoy:v1.33.2}}\n"
)


def _seeds(env=None) -> list[dict]:
    return [{"id": uuid.uuid4(), **row} for row in m073.seed_rows(env or {})]


def _book(env=None, inserted=None):
    return m.ReleaseBook(_seeds(env), env or {}, (inserted if inserted is not None else []).append)


@pytest.fixture(autouse=True)
def _no_llmd_settings(monkeypatch):
    """Calls that read os.environ (convert_router without env=) see the built-in defaults."""
    for key in [k for k in os.environ if k.startswith("APP_LLMD_")]:
        monkeypatch.delenv(key)


@pytest.fixture
def pd_row():
    return _dep()


# ─── the brief's cases ────────────────────────────────────────────────────────


def test_aggregated_without_router_gets_default_features():
    router, pins = m.convert_router("aggregated", None, None)
    assert router["features"].keys() == {"load_balance", "prefix_cache"} and pins == {}


def test_old_structured_pd_fields():
    old = {"peak_prefill_throughput": 20000, "prefix_tokens_to_match": 4096, "epp_replicas": 1}
    router, pins = m.convert_router("pd", None, old)
    assert router["features"]["prefix_affinity"]["peak_prefill_throughput"] == 20000
    assert router["features"]["prefix_affinity"]["max_prefix_tokens_to_match"] == 4096
    assert router["epp"]["replicas"] == 1 and router["advanced"] is None


def test_default_like_values_yaml_becomes_features():
    text = DEFAULT_PD_VALUES_YAML
    router, _ = m.convert_router("pd", None, {"values_yaml": text})
    assert router["advanced"] is None and router["extra_values"] is None


def test_edited_plugins_go_to_advanced():
    text = DEFAULT_PD_VALUES_YAML.replace("token-load-scorer", "queue-scorer")
    router, _ = m.convert_router("pd", None, {"values_yaml": text})
    assert router["advanced"]["feature_set"] == "router-v0.9" and "queue-scorer" in router["advanced"]["epp_config"]


def test_non_plugin_keys_go_to_extra_values():
    values = yaml.safe_load(DEFAULT_AGG_VALUES_YAML)
    values["router"]["epp"]["tolerations"] = [{"key": "gpu"}]
    router, _ = m.convert_router("aggregated", {"values_yaml": yaml.safe_dump(values)}, None)
    assert router["advanced"] is None
    assert yaml.safe_load(router["extra_values"]) == {"router": {"epp": {"tolerations": [{"key": "gpu"}]}}}


def test_pins_are_collected_and_removed():
    text = (
        "router:\n  epp:\n    image: {registry: mirror, repository: epp, tag: v1.0.0}\n"
        "  proxy:\n    presets: {envoy: {image: mirror/envoy:v1.33.2}}\n"
    )
    router, pins = m.convert_router("aggregated", {"values_yaml": text, "chart_version": "v1.0.0"}, None)
    assert pins == {"chart_version": "v1.0.0", "epp_registry": "mirror", "epp_repository": "epp", "epp_tag": "v1.0.0",
                    "envoy_image": "mirror/envoy:v1.33.2"}
    assert router["extra_values"] is None


def test_strip_legacy_keeps_ingress_class():
    pd = {"router": {"ingress_class": "nginx", "values_yaml": "x", "epp_tag": "v"}, "sidecar_image": "s",
          "decode": {"sidecar": {"image": "s", "args": ["--a"]}}}
    assert m.strip_legacy(pd) == {"router": {"ingress_class": "nginx"}, "decode": {"sidecar": {"args": ["--a"]}}}


def test_pd_manifests_unchanged_on_env_release(pd_row):
    before = build_all(pd_row, sidecar_image="ghcr.io/llm-d/llm-d-router-disagg-sidecar:main")
    env = {r["name"]: r for r in _load("073_llmd_releases.py").seed_rows({})}["env-v0.9.0"]
    image = f"{env['sidecar_repository']}:{env['sidecar_tag']}"
    after = build_all(pd_row, sidecar_image=image, sidecar_args=env["sidecar_args"])
    assert before == after


# ─── the copied defaults ──────────────────────────────────────────────────────


def test_default_copies_match_the_old_router_defaults():
    agg = yaml.safe_load(DEFAULT_AGG_VALUES_YAML)
    del agg["router"]["epp"]["image"]
    del agg["router"]["proxy"]["presets"]["envoy"]["image"]
    assert m._AGG_DEFAULT_VALUES == agg
    pd = copy.deepcopy(m._PD_DEFAULT_VALUES)
    assert pd["router"]["modelServers"].pop("matchLabels") == {}  # default_values_yaml() left it out
    assert pd == yaml.safe_load(DEFAULT_PD_VALUES_YAML)
    assert m._PD_TEMPLATE.format(peak_prefill_throughput=33821, prefix_tokens_to_match=131072) == (
        pd["router"]["epp"]["pluginsCustomConfig"]["pd-config.yaml"]
    )


@pytest.mark.parametrize("peak, tokens", [(33821, 131072), (20000, 4096)])
def test_pd_features_render_the_old_template(peak, tokens):
    text = DEFAULT_PD_VALUES_YAML.replace("33821", str(peak)).replace("131072", str(tokens))
    router, _ = m.convert_router("pd", None, {"values_yaml": text}, env={})
    assert router["advanced"] is None
    rendered = llmd_features.render_epp_config(router, mode="pd", feature_set="router-v0.9")
    old = m._PD_TEMPLATE.format(peak_prefill_throughput=peak, prefix_tokens_to_match=tokens)
    assert yaml.safe_load(rendered) == yaml.safe_load(old)


# ─── convert_router ───────────────────────────────────────────────────────────


def _agg_values(**edits) -> str:
    values = yaml.safe_load(DEFAULT_AGG_VALUES_YAML)
    for path, value in edits.items():
        node = values
        *parents, last = path.split("__")
        for key in parents:
            node = node.setdefault(key, {})
        node[last] = value
    return yaml.safe_dump(values, sort_keys=False)


CUSTOM_AGG_CONFIG = (
    "apiVersion: llm-d.ai/v1\nkind: EndpointPickerConfig\nplugins:\n- type: queue-scorer\n"
    "schedulingProfiles:\n- name: default\n  plugins:\n  - pluginRef: queue-scorer\n"
)

# A custom EPP config with an unquoted {{model_name}}: the old code filled it in the values
# text before parsing, so it was valid there.
MODEL_NAME_CONFIG = (
    "apiVersion: llm-d.ai/v1\nkind: EndpointPickerConfig\nplugins:\n- type: token-producer\n"
    "  parameters:\n    modelName: {{model_name}}\n- type: queue-scorer\n"
    "schedulingProfiles:\n- name: default\n  plugins:\n  - pluginRef: queue-scorer\n"
)
MODEL_NAME_VALUES = (
    "router:\n  epp:\n    pluginsConfigFile: custom.yaml\n    pluginsCustomConfig:\n      custom.yaml: |\n"
    + "".join(f"        {line}\n" for line in MODEL_NAME_CONFIG.splitlines())
)
PD_MODEL_NAME_VALUES = DEFAULT_PD_VALUES_YAML.replace(
    "        - type: inflight-load-producer\n",
    "        - type: inflight-load-producer\n          parameters:\n            modelName: {{model_name}}\n",
)

CASES = {
    "agg-none": ("aggregated", None, None),
    "agg-empty": ("aggregated", {}, None),
    "agg-chart-pin-only": ("aggregated", {"chart_version": "v0.9.1"}, None),
    "agg-default-yaml": ("aggregated", {"values_yaml": DEFAULT_AGG_VALUES_YAML}, None),
    "agg-extra": ("aggregated", {"values_yaml": _agg_values(router__epp__tolerations=[{"key": "gpu"}])}, None),
    "agg-sizing": ("aggregated", {"values_yaml": _agg_values(
        router__epp__replicas=3, router__epp__resources={"requests": {"cpu": "2"}},
        router__proxy__resources={"limits": {"memory": "1Gi"}})}, None),
    "agg-plugins": ("aggregated", {"values_yaml": _agg_values(
        router__epp__pluginsConfigFile="custom.yaml",
        router__epp__pluginsCustomConfig={"custom.yaml": CUSTOM_AGG_CONFIG})}, None),
    "agg-pins": ("aggregated", {"values_yaml": MIRROR_TEXT, "chart_version": "v1.0.0"}, None),
    "pd-none": ("pd", None, None),
    "pd-structured": ("pd", None, {"peak_prefill_throughput": 20000, "prefix_tokens_to_match": 4096,
                                   "epp_replicas": 1, "epp_tag": "v0.9.1", "ingress_class": "nginx"}),
    "pd-replicas": ("pd", None, {"epp_replicas": 3}),
    "pd-default-yaml": ("pd", None, {"values_yaml": DEFAULT_PD_VALUES_YAML}),
    "pd-edited": ("pd", None, {"values_yaml": DEFAULT_PD_VALUES_YAML.replace("token-load-scorer", "queue-scorer")}),
    "pd-edited-v1": ("pd", None, {"chart_version": "v1.0.0",
                                  "values_yaml": DEFAULT_PD_VALUES_YAML.replace("token-load-scorer", "queue-scorer")}),
    "pd-owned-and-extra": ("pd", None, {"values_yaml": DEFAULT_PD_VALUES_YAML + (
        "  proxy:\n    configMap: {name: mine}\n  extraKey: 1\nglobal:\n  podLabels: {team: a}\n")}),
    "agg-advanced-model-name": ("aggregated", {"values_yaml": MODEL_NAME_VALUES}, None),
    "pd-advanced-model-name": ("pd", None, {"values_yaml": PD_MODEL_NAME_VALUES}),
}


@pytest.mark.parametrize("mode, agg, pd", CASES.values(), ids=CASES.keys())
def test_converted_routers_are_valid_normalized_and_render(mode, agg, pd):
    router, pins = m.convert_router(mode, agg, pd, env={})
    chart_version = pins.get("chart_version") or ("v0.9.0" if mode == "pd" else "v1.0.0")
    feature_set = m._feature_set_for(chart_version)
    # A fixed point of the app's normalize_router: valid, and stored the way the app stores it.
    assert llmd_features.normalize_router(router, mode=mode, engine="vllm", feature_set=feature_set) == router
    seed = "env-v0.9.0" if feature_set == "router-v0.9" else "v1.0.0"
    release = SimpleNamespace(**{r["name"]: r for r in _seeds()}[seed])
    tags = llmd_releases.image_tags(release, None, pd=mode == "pd")
    values = llmd_render.router_values(router=router, mode=mode, release=release, tags=tags, model_name="llama",
                                       engine="vllm", port=8000, served_model="llama")
    assert values["router"]["modelServers"]["matchLabels"] == {"llm-d.ai/model": "llama"}
    epp = values["router"]["epp"]
    config = epp["pluginsCustomConfig"][epp["pluginsConfigFile"]]
    assert "{{model_name}}" not in config and yaml.safe_load(config)["kind"] == "EndpointPickerConfig"


@pytest.mark.parametrize("case", ["agg-advanced-model-name", "pd-advanced-model-name"])
def test_model_name_in_an_advanced_config_renders_the_served_name(case):
    mode, agg, pd = CASES[case]
    router, pins = m.convert_router(mode, agg, pd, env={})
    # Stored as written; the app fills it when it renders for a deployment.
    assert "modelName: {{model_name}}" in router["advanced"]["epp_config"]
    feature_set = router["advanced"]["feature_set"]
    release = SimpleNamespace(**{r["name"]: r for r in _seeds()}["env-v0.9.0" if mode == "pd" else "v1.0.0"])
    tags = llmd_releases.image_tags(release, None, pd=mode == "pd")
    assert llmd_features.normalize_router(router, mode=mode, engine="vllm", feature_set=feature_set) == router
    values = llmd_render.router_values(router=router, mode=mode, release=release, tags=tags, model_name="llama",
                                       engine="vllm", port=8000, served_model="Qwen/Qwen3-8B")
    epp = values["router"]["epp"]
    config = yaml.safe_load(epp["pluginsCustomConfig"][epp["pluginsConfigFile"]])
    named = [p for p in config["plugins"] if "modelName" in (p.get("parameters") or {})]
    assert [p["parameters"]["modelName"] for p in named] == ["Qwen/Qwen3-8B"]


def test_aggregated_values_sizing_moves_to_epp_and_proxy():
    router, _ = m.convert_router("aggregated", {"values_yaml": CASES["agg-sizing"][1]["values_yaml"]}, None, env={})
    assert router["epp"] == {"replicas": 3, "resources": {"requests": {"cpu": "2"}}}
    assert router["proxy"] == {"resources": {"limits": {"memory": "1Gi"}}}
    assert router["extra_values"] is None


def test_aggregated_custom_plugins_go_to_advanced_with_the_chart_feature_set():
    router, _ = m.convert_router("aggregated", CASES["agg-plugins"][1], None, env={})
    assert router["advanced"] == {"feature_set": "router-v1", "epp_config": CUSTOM_AGG_CONFIG}
    assert router["features"].keys() == {"load_balance", "prefix_cache"}


def test_advanced_feature_set_follows_the_pinned_chart_version():
    router, pins = m.convert_router("pd", None, CASES["pd-edited-v1"][2], env={})
    assert router["advanced"]["feature_set"] == "router-v1" and pins == {"chart_version": "v1.0.0"}


def test_portal_owned_keys_never_reach_extra_values():
    text = _agg_values(
        router__modelServers={"matchLabels": {"a": "b"}, "type": "sglang", "targetPorts": [{"number": 9}]},
        router__epp__flags={"pool-name": "x", "endpoint-selector": "y", "v": 3},
        router__proxy__configMap={"name": "mine"},
        router__inferencePool={"create": True},
    )
    router, _ = m.convert_router("aggregated", {"values_yaml": text}, None, env={})
    extra = yaml.safe_load(router["extra_values"])
    assert extra == {"router": {"epp": {"flags": {"v": 3}}}}
    llmd_render.check_extra_values(extra)


def test_pd_owned_and_other_keys():
    router, _ = m.convert_router("pd", None, CASES["pd-owned-and-extra"][2], env={})
    assert yaml.safe_load(router["extra_values"]) == {"router": {"extraKey": 1}, "global": {"podLabels": {"team": "a"}}}
    assert router["advanced"] is None


def test_model_name_placeholder_survives_in_extra_values():
    text = _agg_values(router__epp__podLabels={"app": "{{model_name}}-router"})
    router, _ = m.convert_router("aggregated", {"values_yaml": text}, None, env={})
    assert "{{model_name}}" in router["extra_values"]
    assert llmd_render.parse_extra_values(router["extra_values"], "llama") == {
        "router": {"epp": {"podLabels": {"app": "llama-router"}}}
    }


def test_pd_epp_replicas_above_one_become_one():
    """Every P/D router has pd_disagg and prefix_affinity, which need a single EPP."""
    router, _ = m.convert_router("pd", None, {"epp_replicas": 3}, env={})
    assert router["epp"] == {"replicas": 1}


def test_pd_structured_pins_and_values_yaml_pins():
    _, pins = m.convert_router("pd", None, CASES["pd-structured"][2], env={})
    assert pins == {"epp_tag": "v0.9.1"}
    text = DEFAULT_PD_VALUES_YAML + "  proxy:\n    image: mirror/envoy:v2\n"
    text = text.replace("    replicas: 1\n", "    replicas: 1\n    image: {registry: mirror, tag: v0.9.2}\n", 1)
    router, pins = m.convert_router("pd", None, {"values_yaml": text, "epp_repository": "team/epp"}, env={})
    assert pins == {"epp_registry": "mirror", "epp_repository": "team/epp", "epp_tag": "v0.9.2",
                    "envoy_image": "mirror/envoy:v2"}
    assert router["extra_values"] is None and router["advanced"] is None


def test_sidecar_pin_prefers_the_decode_block():
    assert m.sidecar_pin(None) is None
    assert m.sidecar_pin({"sidecar_image": "a:1"}) == "a:1"
    assert m.sidecar_pin({"sidecar_image": "a:1", "decode": {"sidecar": {"image": "b:2"}}}) == "b:2"
    assert m.sidecar_pin({"sidecar_image": " ", "decode": {"sidecar": {"image": " "}}}) is None


def test_strip_legacy_edges():
    assert m.strip_legacy(None) is None
    assert m.strip_legacy({"router": {"values_yaml": "x"}, "nixl_port": 5600}) == {"router": {}, "nixl_port": 5600}
    assert m.strip_legacy({"decode": {"replicas": 2, "sidecar": {"image": "s"}}}) == {"decode": {"replicas": 2}}
    cfg = {"router": {"ingress_class": "x", "chart_version": "v"}}
    m.strip_legacy(cfg)
    assert cfg == {"router": {"ingress_class": "x", "chart_version": "v"}}  # pure


# ─── sidecar args ─────────────────────────────────────────────────────────────


def _block(**sidecar) -> dict:
    return {"decode": {"replicas": 1, "sidecar": sidecar}}


def test_recipe_drops_the_legacy_default_sidecar_args():
    assert m.recipe_pd_config(_block(args=list(SIDECAR_ARGS), env={}, requests={}, limits={})) == {
        "decode": {"replicas": 1}
    }
    assert m.recipe_pd_config(_block(args=list(SIDECAR_ARGS), env={"A": "1"})) == _block(env={"A": "1"})


def test_recipe_keeps_chosen_sidecar_args():
    custom = ["--port=8000", "--zap-log-level=3"]
    assert m.recipe_pd_config(_block(image="s:1", args=custom)) == _block(args=custom)


def test_deployment_drops_legacy_args_when_its_release_has_them():
    assert m.deployment_pd_config(_block(args=list(SIDECAR_ARGS), env={}), SIDECAR_ARGS) == {"decode": {"replicas": 1}}


def test_deployment_keeps_legacy_args_when_its_release_differs():
    assert m.deployment_pd_config(_block(args=list(SIDECAR_ARGS)), V1_ARGS) == _block(args=SIDECAR_ARGS)


def test_deployment_gets_explicit_legacy_args_when_its_release_differs():
    """No args stored meant SIDECAR_ARGS; a release with other args must not change that."""
    assert m.deployment_pd_config({"decode": {"replicas": 1}}, V1_ARGS) == _block(args=SIDECAR_ARGS)
    assert m.deployment_pd_config({"decode": {"replicas": 1}}, SIDECAR_ARGS) == {"decode": {"replicas": 1}}


def test_deployment_keeps_chosen_args():
    custom = ["--port=8000", "--zap-log-level=3"]
    assert m.deployment_pd_config(_block(args=custom), SIDECAR_ARGS) == _block(args=custom)


def test_blank_stored_args_meant_the_legacy_default():
    """b0bfdae's sidecar_container ran ``spec.args or SIDECAR_ARGS``: ``args: []`` ran SIDECAR_ARGS.
    Today an explicit empty list would run no args, so it never stays."""
    assert m.recipe_pd_config(_block(args=[])) == {"decode": {"replicas": 1}}
    assert m.deployment_pd_config(_block(args=[]), SIDECAR_ARGS) == {"decode": {"replicas": 1}}
    assert m.deployment_pd_config(_block(args=[], env={"A": "1"}), SIDECAR_ARGS) == _block(env={"A": "1"})
    assert m.deployment_pd_config(_block(args=[]), V1_ARGS) == _block(args=SIDECAR_ARGS)
    assert m.deployment_pd_config(_block(args=None), V1_ARGS) == _block(args=SIDECAR_ARGS)


# ─── release keys and migrated releases ───────────────────────────────────────


def test_default_keys_match_the_seeded_releases():
    inserted = []
    book = _book(inserted=inserted)
    assert book.get(m.release_key({}, None, {}, pd=False))["name"] == "v1.0.0"
    assert book.get(m.release_key({}, None, {}, pd=True))["name"] == "env-v0.9.0"
    assert book.get(m.release_key({}, ENV_SIDECAR, {}, pd=True))["name"] == "env-v0.9.0"
    assert inserted == []


def test_partial_epp_pins_fill_in_like_the_old_defaults():
    """aggregated_router.defaults() split the EPP setting at its last slash and merged values.yaml
    over it per key; P/D filled each blank part from its own setting."""
    agg = m.release_key({"epp_registry": "mirror"}, None, {}, pd=False)
    assert (agg.epp_registry, agg.epp_repository, agg.epp_tag) == ("mirror", "llm-d-router-endpoint-picker", "v1.0.0")
    pd = m.release_key({"epp_registry": "mirror"}, None, {}, pd=True)
    assert (pd.epp_registry, pd.epp_repository) == ("mirror", "llm-d/llm-d-router-endpoint-picker")
    assert pd.epp_tag == "v0.9.0"
    plain = m.release_key({}, None, {}, pd=False)
    assert (plain.epp_registry, plain.epp_repository) == ("ghcr.io", "llm-d/llm-d-router-endpoint-picker")


def test_mirror_env_keys_match_the_mirror_seeds():
    env = {"APP_LLMD_CHART_REPO": "oci://mirror/charts", "APP_LLMD_EPP_IMAGE_REGISTRY": "mirror",
           "APP_LLMD_SIDECAR_IMAGE_REGISTRY": "mirror"}
    inserted = []
    book = _book(env, inserted)
    assert book.get(m.release_key({}, None, env, pd=False))["name"] == "v1.0.0"
    assert book.get(m.release_key({}, None, env, pd=True))["name"] == "env-v0.9.0"
    assert inserted == []


def test_migrated_releases_reuse_a_key_instead_of_duplicating_it():
    inserted = []
    book = _book(inserted=inserted)
    pins = {"chart_version": "v1.0.0", "epp_registry": "mirror", "epp_repository": "team/epp", "epp_tag": "v1.0.0",
            "envoy_image": "mirror/envoy:v1.33.2"}
    first = book.get(m.release_key(pins, None, {}, pd=False))
    assert book.get(m.release_key(dict(pins), None, {}, pd=False)) is first
    # The same EPP image written with another registry/repository split is the same release.
    resplit = {**pins, "epp_registry": "mirror/team", "epp_repository": "epp"}
    assert book.get(m.release_key(resplit, None, {}, pd=False)) is first
    # Migrated releases carry the env sidecar, so a P/D row on it reuses the release too.
    assert book.get(m.release_key(pins, None, {}, pd=True)) is first
    other = book.get(m.release_key({**pins, "epp_tag": "v1.0.1"}, None, {}, pd=False))
    assert [r["name"] for r in inserted] == ["migrated-1", "migrated-2"] and other is inserted[1]
    assert first == {
        "id": first["id"], "name": "migrated-1", "chart_repo": "oci://ghcr.io/llm-d/charts",
        "chart_name": "llm-d-router-standalone", "chart_version": "v1.0.0", "feature_set": "router-v1",
        "epp_registry": "mirror", "epp_repository": "team/epp", "epp_tag": "v1.0.0",
        "envoy_repository": "mirror/envoy", "envoy_tag": "v1.33.2",
        "sidecar_repository": "ghcr.io/llm-d/llm-d-router-disagg-sidecar", "sidecar_tag": "main",
        "sidecar_args": SIDECAR_ARGS, "is_default": False, "archived": False,
        "description": "Pins migrated from recipes and deployments", "created_by": "migration",
        "updated_by": "migration",
    }


def test_pd_keys_compare_the_sidecar_and_aggregated_keys_ignore_it():
    inserted = []
    book = _book(inserted=inserted)
    pinned = book.get(m.release_key({}, "mirror/sidecar:v0.3", {}, pd=True))
    assert pinned["name"] == "migrated-1" and pinned["feature_set"] == "router-v0.9"
    assert (pinned["sidecar_repository"], pinned["sidecar_tag"]) == ("mirror/sidecar", "v0.3")
    assert book.get(m.release_key({}, "mirror/sidecar:v0.3", {}, pd=False))["name"] == "v1.0.0"
    assert book.get(m.release_key({"chart_version": "v0.9.0", "epp_tag": "v0.9.0"}, None, {}, pd=False))["name"] == (
        "env-v0.9.0"
    )


def test_stack_key_reads_the_values_snapshot_and_env_for_blank_chart_columns():
    book = _book()
    pd_stack = {"chart_repo": None, "chart_name": None, "chart_version": None, "epp_registry": None,
                "epp_repository": None, "epp_tag": None, "values_snapshot": {"router": {"epp": {"image": {
                    "registry": "ghcr.io", "repository": "llm-d/llm-d-router-endpoint-picker", "tag": "v0.9.0"}}}}}
    assert book.get(m.stack_release_key(pd_stack, {"decode": {}}, {}, pd=True))["name"] == "env-v0.9.0"
    key = m.stack_release_key(pd_stack, {"sidecar_image": "mirror/sidecar:v0.3"}, {}, pd=True)
    assert (key.sidecar_repository, key.sidecar_tag) == ("mirror/sidecar", "v0.3")
    agg_values = yaml.safe_load(DEFAULT_AGG_VALUES_YAML)
    agg_stack = {"chart_repo": "oci://ghcr.io/llm-d/charts", "chart_name": "llm-d-router-standalone",
                 "chart_version": "v1.0.0", "epp_registry": None, "epp_repository": None, "epp_tag": None,
                 "values_snapshot": agg_values}
    assert book.get(m.stack_release_key(agg_stack, None, {}))["name"] == "v1.0.0"
    agg_values["router"]["proxy"]["image"] = "mirror/envoy:v1.33.2"
    assert m.stack_release_key(agg_stack, None, {}).envoy_repository == "mirror/envoy"


def test_standalone_stack_matches_chart_name_version_and_epp_tag_not_the_registry():
    book = _book()
    stack = {"chart_repo": "oci://elsewhere", "chart_name": "llm-d-router-standalone", "chart_version": "v1.1.0", "epp_registry": None,
             "epp_repository": None, "epp_tag": None,
             "values_snapshot": {"router": {"epp": {"image": {"registry": "m", "repository": "e", "tag": "v1.1.0"}}}}}
    assert book.standalone(stack)["name"] == "v1.1.0"
    assert book.standalone({**stack, "chart_version": "v2.0.0"}) is None
    assert book.standalone({**stack, "chart_name": "x"}) is None  # another chart: left unlabelled


# ─── deployments: what runs does not change ───────────────────────────────────


def _release_obj(row: dict) -> SimpleNamespace:
    return SimpleNamespace(**row)


PD_CASES = {
    "no-sidecar-block": ({}, None),
    "legacy-args-block": (
        {"decode": {"sidecar": {"args": list(SIDECAR_ARGS), "env": {}, "requests": {}, "limits": {}}}}, None
    ),
    "decode-image-pin": ({"decode": {"sidecar": {"image": "mirror/sidecar:v0.3", "args": list(SIDECAR_ARGS)}}}, None),
    "sidecar-image-and-custom-args": ({"sidecar_image": "mirror/sidecar:v0.4",
                                       "decode": {"sidecar": {"args": ["--port=8000", "--zap-log-level=3"]}}}, None),
    "both-image-pins": ({"sidecar_image": "mirror/sidecar:v0.4",
                         "decode": {"sidecar": {"image": "mirror/sidecar:v0.5", "env": {"A": "1"}}}}, None),
    "v1-release-no-block": ({"sidecar_image": "ghcr.io/llm-d/llm-d-router-disagg-sidecar:v1.0.0",
                             "router": {"chart_version": "v1.0.0", "epp_tag": "v1.0.0"}}, "v1.0.0"),
    "v1-release-legacy-args": ({"sidecar_image": "ghcr.io/llm-d/llm-d-router-disagg-sidecar:v1.0.0",
                                "router": {"chart_version": "v1.0.0", "epp_tag": "v1.0.0"},
                                "decode": {"sidecar": {"args": list(SIDECAR_ARGS)}}}, "v1.0.0"),
    "blank-args": ({"decode": {"sidecar": {"args": []}}}, "env-v0.9.0"),
    "v1-release-blank-args": ({"sidecar_image": "ghcr.io/llm-d/llm-d-router-disagg-sidecar:v1.0.0",
                               "router": {"chart_version": "v1.0.0", "epp_tag": "v1.0.0"},
                               "decode": {"sidecar": {"args": []}}}, "v1.0.0"),
    "untagged-sidecar-pin": ({"sidecar_image": "mirror/sidecar"}, "migrated-1"),
    "untagged-sidecar-pin-with-registry-port": ({"decode": {"sidecar": {"image": "registry:5000/sidecar"}}},
                                                "migrated-1"),
}


@pytest.mark.parametrize("legacy, release_name", PD_CASES.values(), ids=PD_CASES.keys())
def test_pd_deployment_manifests_do_not_change(legacy, release_name):
    base = _dep()
    old_cfg = {**base.pd_config, **legacy,
               "decode": {**base.pd_config["decode"], **legacy.get("decode", {})}}
    # b0bfdae: sidecar image = decode.sidecar.image, else pd_config.sidecar_image, else the portal setting;
    # args = decode.sidecar.args if not empty, else SIDECAR_ARGS. Today's build_all does the same with no
    # release, except that it runs an empty list as given, so blank args are spelled out for it here.
    ran_cfg = copy.deepcopy(old_cfg)
    if ran_cfg["decode"].get("sidecar", {}).get("args") == []:
        ran_cfg["decode"]["sidecar"]["args"] = list(SIDECAR_ARGS)
    before = build_all(_dep(pd_config=ran_cfg), sidecar_image=old_cfg.get("sidecar_image") or ENV_SIDECAR)

    row = {"id": uuid.uuid4(), "serving_mode": "pd", "aggregated_router": None, "pd_config": old_cfg,
           "router_stack_id": None}
    update = m.deployment_update(row, None, _book(), {})
    release = _release_obj(update["release"])
    if release_name:
        assert release.name == release_name
    image, args = llmd_releases.sidecar(release, update["llmd_image_tags"])
    after = build_all(_dep(pd_config=update["pd_config"], llmd_release_id=release.id), sidecar_image=image,
                      sidecar_args=args)
    assert before == after
    tag = update["llmd_image_tags"]["sidecar"]
    assert image == (f"{release.sidecar_repository}:{tag}" if tag else release.sidecar_repository)


def test_untagged_image_pins_stay_untagged():
    """An image without a tag is pulled as :latest, but writing ``:latest`` would change the
    rendered string and so the Deployment. The release keeps a blank tag instead."""
    assert m._split_image("mirror/sidecar") == ("mirror/sidecar", "")
    assert m._split_image("registry:5000/sidecar") == ("registry:5000/sidecar", "")
    assert m._split_image("registry:5000/sidecar:v1") == ("registry:5000/sidecar", "v1")
    inserted = []
    key = m.release_key({"envoy_image": "mirror/envoy"}, "mirror/sidecar", {}, pd=True)
    release = m.ReleaseBook(_seeds(), {}, inserted.append).get(key)
    assert (release["sidecar_repository"], release["sidecar_tag"]) == ("mirror/sidecar", "")
    assert (release["envoy_repository"], release["envoy_tag"]) == ("mirror/envoy", "")
    tags = m.image_tags(key, release, pd=True)
    images = llmd_releases.images(_release_obj(release), tags)
    assert (images["sidecar"], images["envoy"]) == ("mirror/sidecar", "mirror/envoy")


def test_pd_deployment_with_a_stack_takes_the_stack_release():
    stack = {"id": uuid.uuid4(), "chart_repo": None, "chart_name": None, "chart_version": None,
             "epp_registry": None, "epp_repository": None, "epp_tag": "v0.9.1",
             "values_snapshot": {"router": {"epp": {"image": {
                 "registry": "ghcr.io", "repository": "llm-d/llm-d-router-endpoint-picker", "tag": "v0.9.1"}}}}}
    row = {"id": uuid.uuid4(), "serving_mode": "pd", "aggregated_router": None,
           "pd_config": {"router": {"epp_tag": "v0.0.1"}}, "router_stack_id": stack["id"]}
    inserted = []
    update = m.deployment_update(row, stack, _book(inserted=inserted), {})
    assert update["release"]["name"] == "migrated-1" and update["release"]["epp_tag"] == "v0.9.1"
    assert update["llmd_image_tags"] == {"epp": "v0.9.1", "envoy": "distroless-v1.33.2", "sidecar": "main"}
    assert update["pd_config"] == {"router": {}}


@pytest.mark.parametrize("aggregated_router", [None, {}, {"values_yaml": MIRROR_TEXT, "chart_version": "v1.0.0"}])
def test_aggregated_deployment_keeps_its_ingress_choice(aggregated_router):
    row = {"id": uuid.uuid4(), "serving_mode": "aggregated", "aggregated_router": aggregated_router,
           "pd_config": None, "router_stack_id": None}
    update = m.deployment_update(row, None, _book(), {})
    release_id = update["release"]["id"] if update["release"] else None
    after = build_all(_dep(serving_mode="aggregated", pd_config=None, router_cutover_pending=False,
                           llmd_release_id=release_id))
    # b0bfdae: a single-pool deployment kept its own Ingress only without aggregated_router.
    assert ("Ingress" in [d["kind"] for d in after]) is (aggregated_router is None)
    assert update["router"]["features"].keys() == {"load_balance", "prefix_cache"}
    if aggregated_router is None:
        assert update["llmd_image_tags"] is None and update["release"] is None
    else:
        assert update["llmd_image_tags"]["epp"] == "v1.0.0" and "sidecar" not in update["llmd_image_tags"]


def test_aggregated_deployment_with_a_stack_records_what_the_stack_runs():
    stack = {"id": uuid.uuid4(), "chart_repo": "oci://ghcr.io/llm-d/charts", "chart_name": "llm-d-router-standalone",
             "chart_version": "v1.0.0", "epp_registry": None, "epp_repository": None, "epp_tag": None,
             "values_snapshot": yaml.safe_load(DEFAULT_AGG_VALUES_YAML)}
    row = {"id": uuid.uuid4(), "serving_mode": "aggregated", "aggregated_router": {}, "pd_config": None,
           "router_stack_id": stack["id"]}
    update = m.deployment_update(row, stack, _book(), {})
    assert update["release"]["name"] == "v1.0.0"
    assert update["llmd_image_tags"] == {"epp": "v1.0.0", "envoy": "distroless-v1.33.2"}


def test_recipe_update_creates_a_release_only_for_pins():
    inserted = []
    book = _book(inserted=inserted)
    plain = m.recipe_update({"serving_mode": "aggregated", "aggregated_router": None, "pd_config": None}, book, {})
    assert plain["router"]["features"].keys() == {"load_balance", "prefix_cache"} and plain["pd_config"] is None
    pinned = m.recipe_update(
        {"serving_mode": "pd", "aggregated_router": None,
         "pd_config": {"sidecar_image": "mirror/sidecar:v0.3", "router": {"ingress_class": "x", "epp_replicas": 1},
                       "decode": {"sidecar": {"args": list(SIDECAR_ARGS)}}}},
        book, {},
    )
    assert pinned["pd_config"] == {"router": {"ingress_class": "x"}, "decode": {}}
    assert [r["name"] for r in inserted] == ["migrated-1"]


# ─── rows that lose data are logged ───────────────────────────────────────────


def _logged(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "alembic.runtime.migration"]


def test_pd_replicas_above_one_are_logged(caplog):
    caplog.set_level(logging.INFO, logger="alembic.runtime.migration")
    row = {"id": "r-1", "serving_mode": "pd", "aggregated_router": None,
           "pd_config": {"router": {"epp_replicas": 3}}, "router_stack_id": None}
    m.deployment_update(row, None, _book(), {})
    (line,) = _logged(caplog)
    assert line.startswith("custom_model_deployment r-1: ") and "EPP replicas 3" in line


def test_pd_values_yaml_deletions_are_logged(caplog):
    caplog.set_level(logging.INFO, logger="alembic.runtime.migration")
    text = DEFAULT_PD_VALUES_YAML.replace("  inferencePool:\n    create: false\n", "")
    m.recipe_update({"id": "r-2", "serving_mode": "pd", "aggregated_router": None,
                     "pd_config": {"router": {"values_yaml": text}}}, _book(), {})
    (line,) = _logged(caplog)
    assert line.startswith("custom_serving_recipe r-2: ") and "router.inferencePool.create" in line


def test_a_chart_built_in_plugins_file_is_logged(caplog):
    caplog.set_level(logging.INFO, logger="alembic.runtime.migration")
    text = _agg_values(router__epp__pluginsConfigFile="default-plugins.yaml")
    router, _ = m.convert_router("aggregated", {"values_yaml": text}, None, env={})
    assert router["features"].keys() == {"load_balance", "prefix_cache"} and router["advanced"] is None
    m.recipe_update({"id": "r-3", "serving_mode": "aggregated", "aggregated_router": {"values_yaml": text},
                     "pd_config": None}, _book(), {})
    (line,) = _logged(caplog)
    assert line.startswith("custom_serving_recipe r-3: ") and "default-plugins.yaml" in line


def test_rows_that_lose_several_things_log_one_line(caplog):
    caplog.set_level(logging.INFO, logger="alembic.runtime.migration")
    text = DEFAULT_PD_VALUES_YAML.replace("replicas: 1", "replicas: 2").replace(
        "  inferencePool:\n    create: false\n", "")
    m.recipe_update({"id": "r-4", "serving_mode": "pd", "aggregated_router": None,
                     "pd_config": {"router": {"values_yaml": text}}}, _book(), {})
    (line,) = _logged(caplog)
    assert "EPP replicas 2" in line and "router.inferencePool.create" in line


def test_portal_owned_keys_that_are_dropped_are_logged(caplog):
    caplog.set_level(logging.INFO, logger="alembic.runtime.migration")
    mode, agg, pd = CASES["pd-owned-and-extra"]
    m.recipe_update({"id": "r-5", "serving_mode": mode, "aggregated_router": agg,
                     "pd_config": {"router": pd}}, _book(), {})
    (line,) = _logged(caplog)
    assert line.startswith("custom_serving_recipe r-5: ") and "router.proxy.configMap.name" in line


LOSSY_CASES = {"pd-replicas", "pd-owned-and-extra"}


@pytest.mark.parametrize("case", [c for c in CASES if c not in LOSSY_CASES])
def test_rows_without_losses_log_nothing(case, caplog):
    caplog.set_level(logging.INFO, logger="alembic.runtime.migration")
    mode, agg, pd = CASES[case]
    m.recipe_update({"id": case, "serving_mode": mode, "aggregated_router": agg,
                     "pd_config": {"router": pd} if pd is not None else ({} if mode == "pd" else None)}, _book(), {})
    assert _logged(caplog) == []


def test_models_no_longer_map_aggregated_router():
    from app.db.models.custom_model_deployment import CustomModelDeployment
    from app.db.models.custom_serving_recipe import CustomServingRecipe

    assert "aggregated_router" not in CustomModelDeployment.__table__.c
    assert "aggregated_router" not in CustomServingRecipe.__table__.c
