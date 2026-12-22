"""Prefill/decode serving: schema, role merge, kv-transfer flags, manifests, runtime, status."""

import json
import types

import pytest

from app.db.models.custom_model_deployment import CustomModelDeployment
from app.db.models.custom_serving_recipe import CustomServingRecipe
from app.services import pd_serving
from app.services.benchmark_serving import build_ephemeral_deployment
from app.services.model_deployment_manifests import (
    build_all,
    build_deployment,
    build_pd_deployments,
    build_pd_services,
    k8s_resource_names,
)
from app.services.pd_serving import (
    derive_pd_status,
    kv_transfer_config,
    role_view,
    validate_pd_config,
    validate_runtime,
)
from app.services.serving_probes import render_probes, validate_probes
from tests._storage import legacy_entry


def _dep(**kw):
    base = dict(
        id="00000000-0000-0000-0000-000000000001",
        model_name="glm",
        namespace="ns",
        image="vllm/vllm-openai:nightly",
        replicas=1,
        gpu_count=8,
        gpu_resource_key="nvidia.com/gpu",
        cpu_request=None,
        cpu_limit=None,
        memory_request=None,
        memory_limit=None,
        node_selector={"gpu-type": "h200"},
        tolerations=None,
        storages=[legacy_entry("weights", "/models")],
        model_path="zai-org/GLM-5.3-Flash",
        vllm_extra_args=None,
        env={"VLLM_KV_CACHE_LAYOUT": "HND"},
        engine="vllm",
        engine_args={"tensor-parallel-size": 8, "kv-cache-dtype": "fp8", "reasoning-parser": "glm47"},
        probes=None,
        gpu_type="h200",
        serving_mode="pd",
        runtime=None,
        pd_config={
            "prefill": {
                "replicas": 2,
                "gpu_count": 8,
                "engine_args": {"compilation-config": '{"cudagraph_mm_encoder": true}'},
            },
            "decode": {
                "replicas": 1,
                "engine_args": {"compilation-config": '{"cudagraph_mode":"FULL_DECODE_ONLY"}', "max-num-seqs": 512},
                "vllm_extra_args": ["--enable-auto-tool-choice"],
                "env": {"DECODE_ONLY": "1"},
            },
            "nixl_port": 5600,
            "kv_transfer_extra": {"kv_load_failure_policy": "fail"},
        },
        ingress_host="x",
        ingress_path="/",
        ingress_class="nginx",
    )
    base.update(kw)
    return types.SimpleNamespace(**base)


# ─── schema ───────────────────────────────────────────────────────────────────


def test_schema_columns():
    for model in (CustomServingRecipe, CustomModelDeployment):
        cols = model.__table__.columns
        assert cols["serving_mode"].server_default.arg == "aggregated"
        assert cols["pd_config"].nullable and cols["runtime"].nullable
    cols = CustomModelDeployment.__table__.columns
    assert cols["pd_status"].nullable
    assert cols["router_stack_created"].server_default.arg == "false"
    fk = next(iter(cols["router_stack_id"].foreign_keys))
    assert fk.ondelete == "SET NULL" and fk.column.table.name == "custom_llmd_stack"


def test_validate_pd_config_defaults_and_errors():
    out = validate_pd_config(None, engine="vllm", base_extra_args=None)
    assert out["prefill"]["replicas"] == 1 and out["decode"]["replicas"] == 1
    assert out["nixl_port"] == 5600 and out["router"] == {}
    with pytest.raises(ValueError, match="requires engine 'vllm'"):
        validate_pd_config({}, engine="sglang", base_extra_args=None)
    with pytest.raises(ValueError, match="--kv-transfer-config"):
        validate_pd_config({}, engine="vllm", base_extra_args=["--kv-transfer-config={}"])
    with pytest.raises(ValueError, match="--port"):
        validate_pd_config({"decode": {"vllm_extra_args": ["--port", "9000"]}}, engine="vllm", base_extra_args=None)
    with pytest.raises(ValueError):
        validate_pd_config({"nixl_port": 80}, engine="vllm", base_extra_args=None)


def test_validate_runtime():
    assert validate_runtime(None) is None
    assert validate_runtime({"host_ipc": False, "privileged": False}) is None
    assert validate_runtime({"shm_size_gi": 20, "privileged": True, "extra_resources": {"rdma/ib": "1"}}) == {
        "shm_size_gi": 20,
        "privileged": True,
        "extra_resources": {"rdma/ib": "1"},
    }
    with pytest.raises(ValueError):
        validate_runtime({"extra_resources": {"ib": "1"}})


def test_validate_runtime_access_log_paths():
    assert validate_runtime({"access_log_exclude_paths": []}) == {"access_log_exclude_paths": []}
    assert validate_runtime({"access_log_exclude_paths": ["/health", "/health", "/v1/models"]}) == {
        "access_log_exclude_paths": ["/health", "/v1/models"],
    }
    for path in ("health", "/foo bar", "/metrics?x=1", "/a,/b"):
        with pytest.raises(ValueError, match="absolute URL path"):
            validate_runtime({"access_log_exclude_paths": [path]})


def _pool_args(dep) -> list[list[str]]:
    return [m["spec"]["template"]["spec"]["containers"][0]["args"] for m in build_pd_deployments(dep)]


def test_pd_pools_report_cached_tokens_unless_turned_off():
    switch = "--enable-prompt-tokens-details"
    assert [args.count(switch) for args in _pool_args(_dep())] == [1, 1]
    # The recipe turns it off for both pools; one pool may also turn it off on its own.
    off = {"enable-prompt-tokens-details": False}
    assert [args.count(switch) for args in _pool_args(_dep(engine_args=off))] == [0, 0]
    one = _dep(pd_config={"decode": {"engine_args": off}})
    assert [args.count(switch) for args in _pool_args(one)] == [1, 0]
    # Typed in the recipe's free-text args, it is not repeated.
    assert [args.count(switch) for args in _pool_args(_dep(vllm_extra_args=[switch]))] == [1, 1]


def test_pd_access_log_filter_per_pool():
    dep = _dep(pd_config={"decode": {"runtime": {"access_log_exclude_paths": []}}})
    prefill, decode = build_pd_deployments(dep)
    prefill_args = prefill["spec"]["template"]["spec"]["containers"][0]["args"]
    decode_args = decode["spec"]["template"]["spec"]["containers"][0]["args"]
    assert prefill_args[-1] == "--disable-access-log-for-endpoints=/health,/metrics,/v1/models"
    assert not any("disable-access-log-for-endpoints" in arg for arg in decode_args)


def test_startup_probe_schema():
    assert validate_probes({"startup": {"period_seconds": 30}}) == {"startup": {"period_seconds": 30}}
    dep = _dep(serving_mode="aggregated", probes=None)
    assert "startupProbe" not in render_probes(dep)
    dep = _dep(serving_mode="aggregated", probes={"startup": {}})
    assert render_probes(dep)["startupProbe"]["failureThreshold"] == 120


# ─── merge + flags ────────────────────────────────────────────────────────────


def test_role_view_merges_base_and_role():
    d = role_view(_dep(), "decode")
    assert d.port == 8200 and d.replicas == 1 and d.gpu_count == 8 and d.gpu_type == "h200"
    assert d.engine_args == {
        "tensor-parallel-size": 8,
        "kv-cache-dtype": "fp8",
        "reasoning-parser": "glm47",
        "compilation-config": '{"cudagraph_mode":"FULL_DECODE_ONLY"}',
        "max-num-seqs": 512,
    }
    assert d.extra_args == ["--enable-auto-tool-choice"]
    assert d.env == {"VLLM_KV_CACHE_LAYOUT": "HND", "DECODE_ONLY": "1"}
    p = role_view(_dep(), "prefill")
    assert p.port == 8000 and p.replicas == 2
    assert p.engine_args["compilation-config"] == '{"cudagraph_mm_encoder": true}'
    assert "max-num-seqs" not in p.engine_args and p.extra_args == []


def test_kv_transfer_config_roles_and_extras():
    assert json.loads(kv_transfer_config("prefill", None)) == {
        "kv_connector": "NixlConnector",
        "kv_role": "kv_producer",
    }
    out = json.loads(
        kv_transfer_config("decode", {"kv_role": "kv_producer", "kv_connector": "X", "kv_load_failure_policy": "fail"})
    )
    assert out == {"kv_connector": "NixlConnector", "kv_role": "kv_consumer", "kv_load_failure_policy": "fail"}


# ─── manifests ────────────────────────────────────────────────────────────────


def _by_name(manifests):
    return {m["metadata"]["name"]: m for m in manifests}


def test_pd_deployments_render_roles():
    deps = build_pd_deployments(_dep(), sidecar_image="ghcr.io/llm-d/llm-d-router-disagg-sidecar:v0.9.0")
    m = _by_name(deps)
    assert set(m) == {"glm-dep-pf", "glm-dep-dc"}

    pre = m["glm-dep-pf"]
    pod = pre["spec"]["template"]["spec"]
    c = pod["containers"][0]
    assert pre["spec"]["replicas"] == 2
    assert pre["spec"]["selector"]["matchLabels"] == {
        "llm-ops/managed-by": "llm-ops-portal",
        "llm-ops/model-name": "glm",
        "llm-ops/pd-role": "prefill",
    }
    assert pre["spec"]["template"]["metadata"]["labels"]["llm-d.ai/role"] == "prefill"
    assert pre["spec"]["template"]["metadata"]["labels"]["llm-d.ai/model"] == "glm"
    assert c["args"][:6] == [
        "--model",
        "zai-org/GLM-5.3-Flash",
        "--port",
        "8000",
        "--kv-transfer-config",
        '{"kv_connector":"NixlConnector","kv_role":"kv_producer","kv_load_failure_policy":"fail"}',
    ]
    assert "--compilation-config" in c["args"] and '{"cudagraph_mm_encoder": true}' in c["args"]
    assert c["ports"] == [
        {"containerPort": 8000, "name": "http"},
        {"containerPort": 5600, "name": "nixl", "protocol": "TCP"},
    ]
    env = {e["name"]: e for e in c["env"]}
    assert env["VLLM_NIXL_SIDE_CHANNEL_HOST"] == {
        "name": "VLLM_NIXL_SIDE_CHANNEL_HOST",
        "valueFrom": {"fieldRef": {"fieldPath": "status.podIP"}},
    }
    assert env["VLLM_NIXL_SIDE_CHANNEL_PORT"]["value"] == "5600" and env["VLLM_KV_CACHE_LAYOUT"]["value"] == "HND"
    assert c["resources"]["limits"]["nvidia.com/gpu"] == "8"
    assert c["readinessProbe"]["httpGet"]["port"] == 8000 and c["startupProbe"]["failureThreshold"] == 120
    assert "initContainers" not in pod
    assert pod["nodeSelector"] == {"gpu-type": "h200"}
    assert {v["name"] for v in pod["volumes"]} == {"model-weights"}

    dec = m["glm-dep-dc"]
    pod = dec["spec"]["template"]["spec"]
    c = pod["containers"][0]
    assert dec["spec"]["replicas"] == 1
    assert c["args"][2:4] == ["--port", "8200"]
    assert '"kv_role":"kv_consumer"' in c["args"][5]
    assert "--max-num-seqs" in c["args"] and c["args"][-2] == "--enable-auto-tool-choice"
    assert c["args"][-1] == "--disable-access-log-for-endpoints=/health,/metrics,/v1/models"
    assert c["ports"][0] == {"containerPort": 8200, "name": "http"}
    assert c["readinessProbe"]["httpGet"]["port"] == 8200
    assert {e["name"]: e.get("value") for e in c["env"]}["DECODE_ONLY"] == "1"
    sidecar = pod["initContainers"][0]
    assert sidecar["name"] == "routing-proxy" and sidecar["image"].endswith(":v0.9.0")
    assert sidecar["args"] == ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-proxy=false"]
    assert sidecar["restartPolicy"] == "Always" and sidecar["ports"][0]["containerPort"] == 8000


def test_sidecar_image_precedence():
    """The recipe's decode sidecar image, else the one the deployment's release gives, else the
    portal's own (rows that record no release)."""
    def image(dep, **kw):
        return _by_name(build_pd_deployments(dep, **kw))["glm-dep-dc"]["spec"]["template"]["spec"][
            "initContainers"][0]["image"]

    assert image(_with_sidecar({"image": "internal/sidecar:1"}), sidecar_image="ghcr.io/x:y") == "internal/sidecar:1"
    assert image(_dep(), sidecar_image="ghcr.io/x:y") == "ghcr.io/x:y"
    assert image(_dep()) == pd_serving.DEFAULT_SIDECAR_IMAGE


def test_pd_services_and_build_all_have_no_ingress():
    svcs = _by_name(build_pd_services(_dep()))
    assert set(svcs) == {"glm-svc-pf", "glm-svc-dc"}
    assert svcs["glm-svc-dc"]["spec"]["selector"]["llm-ops/pd-role"] == "decode"
    assert svcs["glm-svc-dc"]["spec"]["ports"][0]["targetPort"] == 8000
    kinds = [m["kind"] for m in build_all(_dep())]
    assert kinds == ["Deployment", "Deployment", "Service", "Service"]
    assert k8s_resource_names(_dep()) == {
        "prefill_deployment": "glm-dep-pf",
        "decode_deployment": "glm-dep-dc",
        "prefill_service": "glm-svc-pf",
        "decode_service": "glm-svc-dc",
    }


def test_pd_requires_vllm():
    with pytest.raises(ValueError):
        build_pd_deployments(_dep(engine="sglang"))


# ─── runtime (both modes) ─────────────────────────────────────────────────────


def test_runtime_renders_shm_hostipc_privileged_extra_resources():
    dep = _dep(
        serving_mode="aggregated",
        runtime={"shm_size_gi": 20, "host_ipc": True, "privileged": True, "extra_resources": {"rdma/ib": "1"}},
    )
    pod = build_deployment(dep)["spec"]["template"]["spec"]
    c = pod["containers"][0]
    assert pod["hostIPC"] is True
    assert c["securityContext"] == {"privileged": True}
    assert {"name": "shm", "emptyDir": {"medium": "Memory", "sizeLimit": "20Gi"}} in pod["volumes"]
    assert {"name": "shm", "mountPath": "/dev/shm"} in c["volumeMounts"]
    assert c["resources"]["limits"]["rdma/ib"] == "1" and c["resources"]["requests"]["rdma/ib"] == "1"


def test_aggregated_output_unchanged_without_runtime():
    dep = _dep(
        serving_mode="aggregated",
        runtime=None,
        pd_config=None,
        node_selector=None,
        pvc_name=None,
        pvc_mount_path=None,
        env=None,
        engine_args=None,
        gpu_count=0,
    )
    m = build_deployment(dep)
    pod = m["spec"]["template"]["spec"]
    # terminationGracePeriodSeconds and the preStop lifecycle are rollout defaults, rendered always.
    assert list(pod.keys()) == ["containers", "volumes", "terminationGracePeriodSeconds"]
    c = pod["containers"][0]
    assert list(c.keys()) == [
        "name", "image", "args", "ports", "resources", "env", "volumeMounts", "readinessProbe", "lifecycle",
    ]
    assert c["resources"] == {} and "securityContext" not in c and "hostIPC" not in pod
    assert m["spec"]["selector"]["matchLabels"] == {"llm-ops/managed-by": "llm-ops-portal", "llm-ops/model-name": "glm"}
    assert k8s_resource_names(dep) == {
        "deployment": "glm-dep",
        "service": "glm-svc",
        "ingress": "glm-ing",
    }


def test_benchmark_clone_refuses_pd():
    base = CustomModelDeployment(
        model_name="b",
        namespace="ns",
        image="img",
        replicas=1,
        gpu_count=1,
        gpu_resource_key="nvidia.com/gpu",
        model_path="/w/m",
        ingress_host="x",
        ingress_path="/",
        ingress_class="nginx",
        engine="vllm",
        serving_mode="pd",
    )
    with pytest.raises(ValueError, match="P/D"):
        build_ephemeral_deployment(base, name="e", namespace="ns", overrides=None)


# ─── status derivation ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "prefill,decode,expected",
    [
        (("Ready", None), ("Ready", None), ("Ready", None)),
        (("Ready", None), ("Pending", "No ready pods yet"), ("Pending", "decode: No ready pods yet")),
        (("Updating", "1/2 pods ready"), ("Ready", None), ("Updating", "prefill: 1/2 pods ready")),
        (
            ("Failed", "Deployment progress deadline exceeded"),
            ("Ready", None),
            ("Failed", "prefill: Deployment progress deadline exceeded"),
        ),
        (
            ("Ready", None),
            ("Unhealthy", "ReplicaFailure condition true"),
            ("Unhealthy", "decode: ReplicaFailure condition true"),
        ),
        (("Ready", None), None, ("Unhealthy", "decode: K8s Deployment not found")),
        (("Stopped", "replicas set to 0"), ("Stopped", "replicas set to 0"), ("Stopped", "replicas set to 0")),
    ],
)
def test_derive_pd_status(prefill, decode, expected):
    assert derive_pd_status(prefill, decode) == expected


def test_pd_status_summary():
    status = {"prefill": {"ready": 7, "desired": 8}, "decode": {"ready": 2, "desired": 2}}
    assert pd_serving.pd_status_summary(status) == "D 2/2 · P 7/8"
    assert pd_serving.pd_status_summary(None) is None


def test_role_cpu_memory_override_the_base():
    dep = _dep(
        cpu_request="4",
        memory_limit="32Gi",
        pd_config={"prefill": {"replicas": 1, "cpu_request": "16", "memory_limit": "128Gi"}, "decode": {"replicas": 1}},
    )
    prefill, decode = build_pd_deployments(dep)
    p = prefill["spec"]["template"]["spec"]["containers"][0]["resources"]
    d = decode["spec"]["template"]["spec"]["containers"][0]["resources"]
    assert p["requests"]["cpu"] == "16" and p["limits"]["memory"] == "128Gi"
    assert d["requests"]["cpu"] == "4" and d["limits"]["memory"] == "32Gi"


def test_router_block_keeps_only_ingress_class():
    out = validate_pd_config({"router": {"ingress_class": " internal "}}, engine="vllm", base_extra_args=None)
    assert out["router"] == {"ingress_class": "internal"}
    blank = validate_pd_config({"router": {"ingress_class": ""}}, engine="vllm", base_extra_args=None)
    assert "ingress_class" not in blank["router"]
    for old in ({"epp_replicas": 2}, {"epp_tag": "v0.9.1"}, {"values_yaml": "router: {}"}, {"peak_prefill_throughput": 1}):
        with pytest.raises(ValueError):
            validate_pd_config({"router": old}, engine="vllm", base_extra_args=None)


def test_each_pool_renders_its_own_image_model_storage_probes_runtime_placement():
    dep = _dep(
        image="base:img",
        model_path="/models/base",
        storages=[legacy_entry("base-pvc", "/models")],
        node_selector={"gpu-type": "h200"},
        tolerations=None,
        probes=None,
        runtime=None,
        pd_config={
            "prefill": {
                "replicas": 1,
                "image": "pre:img",
                "model_path": "/models/pre",
                "gpu_resource_key": "amd.com/gpu",
                "storages": [legacy_entry("pre-pvc", "/pre")],
                "probes": {"readiness": {"path": "/ready"}},
                "runtime": {"shm_size_gi": 4, "host_ipc": True},
                "node_selector": {"gpu-type": "mi300"},
                "tolerations": [{"key": "amd", "operator": "Exists"}],
            },
            "decode": {"replicas": 1},
        },
    )
    prefill, decode = build_pd_deployments(dep)
    pre = prefill["spec"]["template"]["spec"]
    dec = decode["spec"]["template"]["spec"]
    pc, dc = pre["containers"][0], dec["containers"][0]
    assert pc["image"] == "pre:img" and dc["image"] == "base:img"
    assert pc["args"][1] == "/models/pre" and dc["args"][1] == "/models/base"
    assert "amd.com/gpu" in pc["resources"]["limits"] and "nvidia.com/gpu" in dc["resources"]["limits"]
    assert pre["volumes"][0]["persistentVolumeClaim"]["claimName"] == "pre-pvc"
    assert pre["volumes"][1]["emptyDir"]["sizeLimit"] == "4Gi" and pre["hostIPC"] is True
    assert dec["volumes"][0]["persistentVolumeClaim"]["claimName"] == "base-pvc" and "hostIPC" not in dec
    assert pc["readinessProbe"]["httpGet"]["path"] == "/ready" and dc["readinessProbe"]["httpGet"]["path"] == "/health"
    assert pre["nodeSelector"] == {"gpu-type": "mi300"} and pre["tolerations"] == [{"key": "amd", "operator": "Exists"}]
    assert dec["nodeSelector"] == {"gpu-type": "h200"} and "tolerations" not in dec


def test_a_decode_pool_can_check_another_port_than_its_server():
    # Data parallel: the ranks listen on 8200 and up, the supervisor that answers for all of them on 8208.
    probes = {"readiness": {"path": "/readyz", "port": 8208}, "liveness": {"port": 8208}, "startup": {"port": 8208}}
    cfg = validate_pd_config(
        {"prefill": {"replicas": 1}, "decode": {"replicas": 1, "probes": probes}}, engine="vllm", base_extra_args=None
    )
    assert cfg["decode"]["probes"] == probes
    prefill, decode = build_pd_deployments(_dep(pd_config=cfg))
    pc = prefill["spec"]["template"]["spec"]["containers"][0]
    dc = decode["spec"]["template"]["spec"]["containers"][0]
    for kind in ("readinessProbe", "livenessProbe", "startupProbe"):
        assert dc[kind]["httpGet"]["port"] == 8208
    assert dc["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert pc["readinessProbe"]["httpGet"]["port"] == 8000 and pc["startupProbe"]["httpGet"]["port"] == 8000


def test_pool_probes_and_runtime_are_validated():
    with pytest.raises(ValueError):
        validate_pd_config(
            {"prefill": {"probes": {"readiness": {"path": "no-slash"}}}}, engine="vllm", base_extra_args=None
        )
    with pytest.raises(ValueError):
        validate_pd_config({"decode": {"runtime": {"shm_size_gi": 0}}}, engine="vllm", base_extra_args=None)
    out = validate_pd_config({"prefill": {"image": " ", "model_path": "/m"}}, engine="vllm", base_extra_args=None)
    assert "image" not in out["prefill"] and out["prefill"]["model_path"] == "/m"


def test_pd_framework_defaults_to_llmd_and_rejects_unknown():
    assert pd_serving.validate_pd_config({}, engine="vllm", base_extra_args=None)["framework"] == "llm-d"
    explicit = pd_serving.validate_pd_config({"framework": "llm-d"}, engine="vllm", base_extra_args=None)
    assert explicit["framework"] == "llm-d"
    with pytest.raises(ValueError):
        pd_serving.validate_pd_config({"framework": "dynamo"}, engine="vllm", base_extra_args=None)


def _extras(role: str, **over) -> dict:
    """Complete P/D settings for ``role``, as the form seeds them."""
    port = 8000 if role == "prefill" else 8200
    kv_role = "kv_producer" if role == "prefill" else "kv_consumer"
    base = {
        "env": {
            "UCX_TLS": "cuda_ipc,cuda_copy,tcp",
            "VLLM_NIXL_SIDE_CHANNEL_HOST": "fieldRef:status.podIP",
            "VLLM_NIXL_SIDE_CHANNEL_PORT": "5700",
        },
        "args": [f"--port={port}", f'--kv-transfer-config={{"kv_connector":"NixlConnector","kv_role":"{kv_role}"}}',
                 "--block-size=128"],
        "labels": {"llm-d.ai/role": role, "llm-d.ai/inferenceServing": "true"},
        "annotations": {"k8s.v1.cni.cncf.io/networks": "multi-nic"},
        "resources": {"rdma/ib": "1"},
    }
    return {**base, **over}


def _with_extras(role: str, extras: dict):
    dep = _dep()
    cfg = {**dep.pd_config, role: {**dep.pd_config[role], "pd_extras": extras}}
    return _dep(pd_config=cfg)


def test_pd_settings_render_verbatim_on_their_pool():
    prefill, decode = build_pd_deployments(_with_extras("prefill", _extras("prefill")))
    tpl = prefill["spec"]["template"]
    c = tpl["spec"]["containers"][0]
    # the settings carry the plumbing: no portal-injected --port / --kv-transfer-config duplicates
    assert c["args"][:2] == ["--model", "zai-org/GLM-5.3-Flash"]
    assert c["args"].count("--port") == 0 and c["args"].count("--kv-transfer-config") == 0
    assert c["args"][-4:] == [
        "--port=8000",
        '--kv-transfer-config={"kv_connector":"NixlConnector","kv_role":"kv_producer"}',
        "--block-size=128",
        "--disable-access-log-for-endpoints=/health,/metrics,/v1/models",
    ]
    env = {e["name"]: e for e in c["env"]}
    assert env["UCX_TLS"]["value"] == "cuda_ipc,cuda_copy,tcp"
    assert env["VLLM_NIXL_SIDE_CHANNEL_PORT"]["value"] == "5700"
    assert env["VLLM_NIXL_SIDE_CHANNEL_HOST"] == {
        "name": "VLLM_NIXL_SIDE_CHANNEL_HOST", "valueFrom": {"fieldRef": {"fieldPath": "status.podIP"}},
    }
    assert [e["name"] for e in c["env"]].count("VLLM_NIXL_SIDE_CHANNEL_HOST") == 1
    assert {"containerPort": 5700, "name": "nixl", "protocol": "TCP"} in c["ports"]
    assert tpl["metadata"]["labels"]["llm-d.ai/inferenceServing"] == "true"
    assert tpl["metadata"]["labels"]["llm-d.ai/role"] == "prefill"
    assert tpl["metadata"]["annotations"] == {"k8s.v1.cni.cncf.io/networks": "multi-nic"}
    assert c["resources"]["limits"]["rdma/ib"] == "1" and c["resources"]["requests"]["rdma/ib"] == "1"
    assert "llm-d.ai/inferenceServing" not in prefill["spec"]["selector"]["matchLabels"]
    # the pool without settings keeps the portal-injected plumbing
    d = decode["spec"]["template"]["spec"]["containers"][0]
    assert "--kv-transfer-config" in d["args"] and d["args"][d["args"].index("--port") + 1] == "8200"
    assert "annotations" not in decode["spec"]["template"]["metadata"]
    assert all(e["name"] != "UCX_TLS" for e in d["env"])


def test_pd_without_settings_renders_as_before():
    """No pd_extras = portal plumbing, no annotations / extra labels (existing P/D deployments don't roll)."""
    for d in build_pd_deployments(_dep()):
        meta = d["spec"]["template"]["metadata"]
        assert "annotations" not in meta
        assert set(meta["labels"]) == {
            "llm-ops/managed-by", "llm-ops/model-name", "llm-d.ai/model", "llm-ops/pd-role", "llm-d.ai/role",
        }
        assert "--kv-transfer-config" in d["spec"]["template"]["spec"]["containers"][0]["args"]


@pytest.mark.parametrize("over", [
    {"env": {"UCX_TLS": "tcp"}},  # side-channel host missing
    {"env": {"VLLM_NIXL_SIDE_CHANNEL_HOST": "fieldRef:"}},
    {"env": {"VLLM_NIXL_SIDE_CHANNEL_HOST": "fieldRef:status.podIP", "VLLM_NIXL_SIDE_CHANNEL_PORT": "abc"}},
    {"labels": {"llm-d.ai/inferenceServing": "true"}},  # role label missing
    {"labels": {"llm-d.ai/role": "decode"}},  # wrong role
    {"labels": {"llm-d.ai/role": "prefill", "llm-d.ai/model": "x"}},
    {"labels": {"llm-d.ai/role": "prefill", "llm-ops/model-name": "x"}},
    {"resources": {"ib": "1"}},
    {"args": ['--kv-transfer-config={"kv_connector":"NixlConnector","kv_role":"kv_producer"}']},  # no --port
    {"args": ["--port=9000", '--kv-transfer-config={"kv_connector":"NixlConnector","kv_role":"kv_producer"}']},
    {"args": ["--port=8000"]},  # no kv config
    {"args": ["--port=8000", "--kv-transfer-config={not json"]},
    {"args": ["--port=8000", '--kv-transfer-config={"kv_connector":"NixlConnector","kv_role":"kv_consumer"}']},
])
def test_pd_settings_reject_broken_or_portal_owned_values(over):
    with pytest.raises(ValueError):
        pd_serving.validate_pd_config(
            {"prefill": {"pd_extras": _extras("prefill", **over)}}, engine="vllm", base_extra_args=None
        )


def test_pd_settings_accept_split_flag_form_and_round_trip():
    split = ["--port", "8200", "--kv-transfer-config", '{"kv_connector":"X","kv_role":"kv_consumer"}']
    ex = _extras("decode", args=split)
    out = pd_serving.validate_pd_config({"decode": {"pd_extras": ex}}, engine="vllm", base_extra_args=None)
    assert out["decode"]["pd_extras"] == ex
    assert "pd_extras" not in out["prefill"]


@pytest.mark.parametrize("role", ["prefill", "decode"])
def test_multi_connector_is_rendered_only_for_selected_pool(role):
    ex = _extras(role)
    kv = {
        "kv_connector": "MultiConnector", "kv_role": "kv_both",
        "kv_connector_extra_config": {"connectors": [
            {"kv_connector": "NixlConnector", "kv_role": "kv_producer" if role == "prefill" else "kv_consumer"},
            {"kv_connector": "OffloadingConnector", "kv_role": "kv_both",
             "kv_connector_extra_config": {"cpu_bytes_to_use": 1 << 30}},
        ]},
    }
    ex["args"][1] = "--kv-transfer-config=" + json.dumps(kv)
    dep = _with_extras(role, ex)
    dep.pd_config = validate_pd_config(dep.pd_config, engine="vllm", base_extra_args=None)
    for pool, manifest in zip(("prefill", "decode"), build_pd_deployments(dep), strict=True):
        args = manifest["spec"]["template"]["spec"]["containers"][0]["args"]
        actual = json.loads(pd_serving.flag_value(args, "--kv-transfer-config"))
        if pool == role:
            assert actual == kv
        else:
            assert actual["kv_connector"] == "NixlConnector"


def test_pd_settings_model_name_placeholder_groups_both_pools():
    dep = _dep(model_name="Org/GLM_5.3")
    def pool(role):
        guide = "{{model_name}}" if role == "prefill" else "{{ model_name }}"
        extras = _extras(role, labels={"llm-d.ai/guide": guide, "llm-d.ai/role": role})
        return {**dep.pd_config[role], "pd_extras": extras}

    cfg = {**dep.pd_config, "prefill": pool("prefill"), "decode": pool("decode")}
    prefill, decode = build_pd_deployments(_dep(model_name="Org/GLM_5.3", pd_config=cfg))
    for d in (prefill, decode):
        assert d["spec"]["template"]["metadata"]["labels"]["llm-d.ai/guide"] == "org-glm-5-3"


def test_gpu_is_requested_and_limited():
    for d in build_pd_deployments(_dep()):
        res = d["spec"]["template"]["spec"]["containers"][0]["resources"]
        assert res["limits"]["nvidia.com/gpu"] == res["requests"]["nvidia.com/gpu"] == "8"


def _with_sidecar(spec: dict):
    dep = _dep()
    return _dep(pd_config={**dep.pd_config, "decode": {**dep.pd_config["decode"], "sidecar": spec}})


def test_decode_sidecar_settings_render_into_the_init_container():
    spec = {
        "image": "registry.local/llm-d/sidecar:v1",
        "args": ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=3"],
        "env": {"POD_IP": "fieldRef:status.podIP", "FOO": "1"},
        "requests": {"cpu": "100m", "memory": "128Mi"},
        "limits": {"memory": "256Mi"},
    }
    _, decode = build_pd_deployments(_with_sidecar(spec), sidecar_image="portal/default:1")
    init = decode["spec"]["template"]["spec"]["initContainers"][0]
    assert init["name"] == "routing-proxy" and init["restartPolicy"] == "Always"
    assert init["image"] == "registry.local/llm-d/sidecar:v1"
    assert init["args"] == spec["args"]
    assert {"name": "POD_IP", "valueFrom": {"fieldRef": {"fieldPath": "status.podIP"}}} in init["env"]
    assert init["resources"] == {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"memory": "256Mi"}}


def test_decode_sidecar_blank_image_falls_back_and_absent_spec_renders_as_before():
    blank = _with_sidecar({"image": " ", "args": ["--port=8000"]})
    _, decode = build_pd_deployments(blank, sidecar_image="portal/default:1")
    assert decode["spec"]["template"]["spec"]["initContainers"][0]["image"] == "portal/default:1"
    _, legacy = build_pd_deployments(_dep(), sidecar_image="portal/default:1")
    init = legacy["spec"]["template"]["spec"]["initContainers"][0]
    assert init["args"] == list(pd_serving.SIDECAR_ARGS) and init["resources"] == {} and "env" not in init


@pytest.mark.parametrize("cfg", [
    {"decode": {"sidecar": {"args": ["--port=9000"]}}},
    {"decode": {"sidecar": {"args": ["--kv-connector=nixlv2"]}}},
    {"prefill": {"sidecar": {"args": ["--port=8000"]}}},
])
def test_decode_sidecar_rejects_wrong_port_or_prefill(cfg):
    with pytest.raises(ValueError):
        pd_serving.validate_pd_config(cfg, engine="vllm", base_extra_args=None)


def test_decode_sidecar_without_args_stores_none_so_the_release_decides():
    """A block that sets only env stores no args; the release's args render, not the portal's."""
    cfg = pd_serving.validate_pd_config(
        {"prefill": {}, "decode": {"sidecar": {"env": {"A": "1"}}}}, engine="vllm", base_extra_args=None
    )
    assert "args" not in cfg["decode"]["sidecar"]
    v1_args = ["--port=8000", "--kv-connector=nixlv2", "--zap-log-level=1", "--secure-serving=false"]
    assert pd_serving.sidecar_container("img", cfg["decode"]["sidecar"], v1_args)["args"] == v1_args


def _routed_pd(release, **kw):
    """A P/D row that records ``release`` and the default P/D features."""
    return _dep(**{"router": None, "llmd_release_id": release.id, "llmd_image_tags": None, **kw})


async def test_stack_values_render_the_deployments_release(mock_db, default_release_v11):
    """The P/D router renders from the release the row records: its EPP image and feature set."""
    from app.services import pd_router

    values, release = await pd_router.stack_values(mock_db, _routed_pd(default_release_v11))
    assert release is default_release_v11
    epp = values["router"]["epp"]
    assert epp["image"]["tag"] == "v1.1.0"
    config = epp["pluginsCustomConfig"][epp["pluginsConfigFile"]]
    assert "apiVersion: llm-d.ai/v1" in config and "peakPrefillThroughput: 33821" in config
    assert values["router"]["modelServers"]["targetPorts"] == [{"number": pd_serving.SIDECAR_PORT}]


async def test_stack_values_keep_each_deployment_to_its_own_pods(mock_db, default_release_v11):
    """Deployments with the same router features select only their own pods (llm-d.ai/model)."""
    from app.services import pd_router

    selectors = [
        (await pd_router.stack_values(mock_db, _routed_pd(default_release_v11, model_name=name)))[0][
            "router"]["modelServers"]["matchLabels"]
        for name in ("glm-a", "glm-b")
    ]
    assert selectors == [{"llm-d.ai/model": "glm-a"}, {"llm-d.ai/model": "glm-b"}]


async def test_stack_values_model_label_is_the_one_the_pods_carry(mock_db, default_release_v11):
    """The selector is the model name as the pods carry it (GLM_5), not a K8s-safe form of it."""
    from app.services import pd_router

    dep = _routed_pd(default_release_v11, model_name="GLM_5")
    pod = build_pd_deployments(dep, sidecar_image="sc:v1")[0]["spec"]["template"]["metadata"]["labels"]
    selector = (await pd_router.stack_values(mock_db, dep))[0]["router"]["modelServers"]["matchLabels"]
    assert selector == {"llm-d.ai/model": "GLM_5"} == {"llm-d.ai/model": pod["llm-d.ai/model"]}


@pytest.mark.parametrize(
    "text",
    ["router: [a]\n", "router:\n  modelServers: x\n", "router:\n  modelServers:\n    matchLabels: [a]\n"],
)
def test_router_values_yaml_path_to_match_labels_must_be_mappings(text):
    with pytest.raises(ValueError, match="must be a mapping"):
        pd_serving.parse_router_values(text, "m")


def test_pd_pools_declare_kv_event_ports():
    cfg = '{"enable_kv_cache_events":true,"endpoint":"tcp://*:5556","replay_endpoint":"tcp://*:5559"}'
    deps = build_pd_deployments(_dep(vllm_extra_args=[f"--kv-events-config={cfg}"]), sidecar_image="sc:v1")
    for m in deps:
        ports = m["spec"]["template"]["spec"]["containers"][0]["ports"]
        assert ports[2:] == [
            {"containerPort": 5556, "name": "kv-events", "protocol": "TCP"},
            {"containerPort": 5559, "name": "kv-replay", "protocol": "TCP"},
        ]


def test_pd_pool_runtime_extra_ports():
    deps = _by_name(build_pd_deployments(_dep(runtime={"extra_ports": {"metrics": 9100}}), sidecar_image="sc:v1"))
    for name in ("glm-dep-pf", "glm-dep-dc"):
        ports = deps[name]["spec"]["template"]["spec"]["containers"][0]["ports"]
        assert ports[2:] == [{"containerPort": 9100, "name": "metrics", "protocol": "TCP"}]


@pytest.mark.parametrize("mode", ["aggregated", "pd"])
async def test_long_model_references_use_matching_service_names_and_labels(mode, mock_db, default_release_v11):
    from app.services import pd_router

    model = "serving-" + "a" * 245
    dep = _dep(model_name=model, serving_mode=mode, router=None, llmd_release_id=None, llmd_image_tags=None)
    if mode == "pd":
        for role in pd_serving.ROLES:
            dep.pd_config[role]["pd_extras"] = {"labels": {"group": "prefix-{{model_name}}"}}
        dep.llmd_release_id = default_release_v11.id
    manifests = build_all(dep)
    pods = [m["spec"]["template"]["metadata"]["labels"] for m in manifests if m["kind"] == "Deployment"]
    services = {m["metadata"]["name"]: m for m in manifests if m["kind"] == "Service"}
    other = k8s_resource_names(_dep(model_name=model + "b", serving_mode=mode))
    for name, svc in services.items():
        assert len(name) <= 63 and name not in other.values()
        assert any(svc["spec"]["selector"].items() <= labels.items() for labels in pods)
    assert all(len(value) <= 63 for labels in pods for value in labels.values())
    if mode == "pd":
        selector = (await pd_router.stack_values(mock_db, dep))[0]["router"]["modelServers"]["matchLabels"]
        assert all(selector.items() <= labels.items() for labels in pods)
        assert len(pd_router.stack_name(dep)) <= 128
    else:
        ingress = next(m for m in manifests if m["kind"] == "Ingress")
        assert ingress["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]["name"] in services
