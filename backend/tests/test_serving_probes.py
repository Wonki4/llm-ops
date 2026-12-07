"""Readiness / liveness probe settings: validation, defaults, manifest rendering, import."""

import types

import pytest

from app.services.model_deployment_manifests import build_deployment
from app.services.recipe_import import build_recipe_draft
from app.services.serving_probes import (
    LIVENESS_DEFAULTS,
    READINESS_DEFAULTS,
    effective_probes,
    probe_from_k8s,
    render_probes,
    validate_probes,
)


def _dep(**kw):
    base = dict(
        id="00000000-0000-0000-0000-000000000001", model_name="m", namespace="ns", image="img", replicas=1,
        gpu_count=0, gpu_resource_key="nvidia.com/gpu", cpu_request=None, cpu_limit=None, memory_request=None,
        memory_limit=None, node_selector=None, tolerations=None, pvc_name=None, pvc_mount_path=None,
        model_path="/w/m", vllm_extra_args=None, env=None, engine="vllm", engine_args=None, probes=None,
        ingress_host="x", ingress_path="/", ingress_class="nginx",
    )
    base.update(kw)
    return types.SimpleNamespace(**base)


# ─── validation / normalisation ───────────────────────────────────────────────


def test_validate_none_and_empty():
    assert validate_probes(None) is None
    assert validate_probes({}) is None
    assert validate_probes({"readiness": None, "liveness": None}) is None


def test_validate_allows_readiness_success_threshold_above_one():
    assert validate_probes({"readiness": {"success_threshold": 2}}) == {"readiness": {"success_threshold": 2}}


def test_validate_drops_unset_fields_and_keeps_liveness_opt_in():
    out = validate_probes({"readiness": {"initial_delay_seconds": 5, "path": None}, "liveness": {}})
    assert out == {"readiness": {"initial_delay_seconds": 5}, "liveness": {}}


@pytest.mark.parametrize(
    "bad",
    [
        {"readiness": {"path": "health"}},
        {"readiness": {"path": "/he alth"}},
        {"readiness": {"period_seconds": 0}},
        {"liveness": {"timeout_seconds": 601}},
        {"readiness": {"failure_threshold": -1}},
        {"startup": {"failure_threshold": 2**31}},  # past what Kubernetes itself stores
        {"readiness": {"initial_delay_seconds": "soon"}},
        {"readiness": {"success_threshold": 0}},
        {"liveness": {"success_threshold": 2}},
        {"startup": {"success_threshold": 2}},
        {"readiness": {"port": 0}},
        {"startup": {"port": 65536}},
        {"liveness": {"port": "supervisor"}},
    ],
)
def test_validate_rejects_bad_values(bad):
    with pytest.raises(ValueError):
        validate_probes(bad)


def test_validate_accepts_any_failure_threshold_kubernetes_accepts():
    """A startup probe with a short period needs thousands of attempts to cover a long model load."""
    for threshold in (1440, 2**31 - 1):
        assert validate_probes({"startup": {"failure_threshold": threshold}}) == {
            "startup": {"failure_threshold": threshold}
        }


def test_validate_keeps_a_probe_port():
    probes = {"readiness": {"path": "/readyz", "port": 8208}, "startup": {"port": 8208}}
    assert validate_probes(probes) == probes


# ─── defaults ─────────────────────────────────────────────────────────────────


def test_effective_probes_defaults_and_merge():
    eff = effective_probes(None)
    assert eff == {"readiness": READINESS_DEFAULTS, "liveness": None, "startup": None}
    eff = effective_probes({"readiness": {"initial_delay_seconds": 5}, "liveness": {"path": "/live"}})
    assert eff["readiness"] == {**READINESS_DEFAULTS, "initial_delay_seconds": 5}
    assert eff["liveness"] == {**LIVENESS_DEFAULTS, "path": "/live"}


# ─── rendering ────────────────────────────────────────────────────────────────


def test_render_default_readiness_probe():
    out = render_probes(_dep())
    assert out == {
        "readinessProbe": {
            "httpGet": {"path": "/health", "port": 8000},
            "initialDelaySeconds": 10,
            "periodSeconds": 15,
            "timeoutSeconds": 3,
            "failureThreshold": 3,
            "successThreshold": 1,
        }
    }
    assert "livenessProbe" not in out


def test_render_custom_readiness_and_liveness():
    dep = _dep(
        probes={"readiness": {"initial_delay_seconds": 5, "period_seconds": 5}, "liveness": {"failure_threshold": 6}}
    )
    out = render_probes(dep)
    assert out["readinessProbe"]["initialDelaySeconds"] == 5
    assert out["readinessProbe"]["periodSeconds"] == 5
    assert out["readinessProbe"]["failureThreshold"] == 3  # untouched default
    assert out["livenessProbe"] == {
        "httpGet": {"path": "/health", "port": 8000},
        "initialDelaySeconds": 10,
        "periodSeconds": 15,
        "timeoutSeconds": 3,
        "failureThreshold": 6,
        "successThreshold": 1,
    }


def test_a_probe_with_its_own_port_is_checked_there_and_the_others_on_the_serving_port():
    dep = _dep(probes={"readiness": {"path": "/readyz", "port": 8208}, "liveness": {}, "startup": {"port": 8208}})
    out = render_probes(dep, port=8200)
    assert out["readinessProbe"]["httpGet"] == {"path": "/readyz", "port": 8208}
    assert out["livenessProbe"]["httpGet"] == {"path": "/health", "port": 8200}
    assert out["startupProbe"]["httpGet"] == {"path": "/health", "port": 8208}


def test_rows_without_the_column_render_defaults():
    dep = _dep()
    del dep.probes
    assert render_probes(dep)["readinessProbe"]["initialDelaySeconds"] == 10


def test_build_deployment_uses_row_probes_for_both_engines():
    for engine in ("vllm", "sglang"):
        dep = _dep(engine=engine, probes={"liveness": {}})
        c = build_deployment(dep)["spec"]["template"]["spec"]["containers"][0]
        assert c["readinessProbe"]["httpGet"] == {"path": "/health", "port": 8000}
        assert c["livenessProbe"]["initialDelaySeconds"] == 10


# ─── import (reverse) ─────────────────────────────────────────────────────────


def test_probe_from_k8s_http_and_unsupported():
    spec, warn = probe_from_k8s(
        {
            "httpGet": {"path": "/ready", "port": 8000},
            "initialDelaySeconds": 7,
            "periodSeconds": 3,
            "failureThreshold": 2,
            "successThreshold": 2,
        }
    )
    assert spec == {
        "path": "/ready",
        "initial_delay_seconds": 7,
        "period_seconds": 3,
        "failure_threshold": 2,
        "success_threshold": 2,
    }
    assert warn is None
    assert probe_from_k8s({"exec": {"command": ["true"]}}) == (None, "probe_unsupported")
    assert probe_from_k8s(None) == (None, None)


def test_probe_from_k8s_keeps_a_port_other_than_the_servers():
    spec, warn = probe_from_k8s({"httpGet": {"path": "/health", "port": 9000}})
    assert spec == {"path": "/health", "port": 9000} and warn is None
    spec, warn = probe_from_k8s({"httpGet": {"path": "/health", "port": "8208"}}, 8200)
    assert spec == {"path": "/health", "port": 8208} and warn is None
    spec, warn = probe_from_k8s({"httpGet": {"path": "/health", "port": 8200}}, 8200)
    assert spec == {"path": "/health"} and warn is None


def test_probe_from_k8s_reads_a_port_name_from_the_containers_ports():
    names = {"http": 8200, "supervisor": 8208}
    spec, warn = probe_from_k8s({"httpGet": {"path": "/readyz", "port": "supervisor"}}, 8200, names)
    assert spec == {"path": "/readyz", "port": 8208} and warn is None
    spec, warn = probe_from_k8s({"httpGet": {"path": "/health", "port": "http"}}, 8200, names)
    assert spec == {"path": "/health"} and warn is None
    # A name the container does not declare cannot be followed: the serving port is checked instead.
    spec, warn = probe_from_k8s({"httpGet": {"path": "/health", "port": "mystery"}}, 8200, names)
    assert spec == {"path": "/health"} and warn == "probe_port_changed"


def test_import_round_trips_probes_through_build_deployment():
    dep = _dep(
        image="vllm/vllm-openai:latest",
        probes={"readiness": {"initial_delay_seconds": 5}, "liveness": {"path": "/live"}},
    )
    manifest = build_deployment(dep)
    c = manifest["spec"]["template"]["spec"]["containers"][0]
    spec = {
        "name": "m-deployment", "namespace": "ns", "labels": {}, "replicas": 1,
        "container": {
            "name": c["name"], "image": c["image"], "command": c.get("command") or [], "args": c["args"],
            "env": [], "env_raw": [], "resources": {}, "ports": c["ports"], "volume_mounts": [],
            "readiness_probe": c["readinessProbe"], "liveness_probe": c["livenessProbe"],
        },
        "volumes": [], "node_selector": None, "tolerations": None,
    }
    out = build_recipe_draft(spec)
    assert out["warnings"] == []
    assert out["draft"]["probes"] == {
        "readiness": {"path": "/health", "initial_delay_seconds": 5, "period_seconds": 15, "timeout_seconds": 3,
                      "failure_threshold": 3, "success_threshold": 1},
        "liveness": {"path": "/live", "initial_delay_seconds": 10, "period_seconds": 15, "timeout_seconds": 3,
                     "failure_threshold": 3, "success_threshold": 1},
    }


def _import_spec(ports, probe_port, args=("--model", "/w/m")):
    return {
        "name": "x", "namespace": "ns", "labels": {}, "replicas": 1, "volumes": [],
        "container": {
            "image": "vllm/vllm-openai:latest", "command": [], "args": list(args), "env": [], "resources": {},
            "ports": ports, "readiness_probe": {"httpGet": {"path": "/readyz", "port": probe_port}},
        },
    }


def test_a_draft_imported_from_a_long_startup_probe_is_a_recipe_the_portal_accepts():
    """The importer copies the cluster's numbers, so validation must not be stricter than the cluster."""
    spec = _import_spec([{"name": "http", "containerPort": 8000}], 8000)
    spec["container"]["startup_probe"] = {
        "httpGet": {"path": "/health", "port": 8000}, "periodSeconds": 5, "failureThreshold": 1440,
    }
    probes = build_recipe_draft(spec)["draft"]["probes"]
    assert probes["startup"] == {"path": "/health", "period_seconds": 5, "failure_threshold": 1440}
    assert validate_probes(probes) == probes


def test_import_keeps_a_probe_on_another_port_of_the_container():
    ports = [{"name": "http", "containerPort": 8000}, {"name": "supervisor", "containerPort": 8208}]
    for probe_port in (8208, "supervisor"):
        out = build_recipe_draft(_import_spec(ports, probe_port))
        assert out["draft"]["probes"] == {"readiness": {"path": "/readyz", "port": 8208}}
        assert "probe_port_changed" not in [w["code"] for w in out["warnings"]]


def test_import_lets_a_probe_on_the_replaced_server_port_follow_the_serving_port():
    # The source listened on 9000; the portal serves on 8000, so its probes move there too.
    out = build_recipe_draft(_import_spec([{"containerPort": 9000}], 9000))
    assert out["draft"]["probes"] == {"readiness": {"path": "/readyz"}}
    codes = [w["code"] for w in out["warnings"]]
    assert "port_changed" in codes and "probe_port_changed" not in codes


def test_import_of_a_decode_pool_leaves_probes_on_its_server_port_without_a_port():
    args = ("--model", "/w/m", "--port", "8200", "--kv-transfer-config", '{"kv_role":"kv_consumer"}')
    out = build_recipe_draft(_import_spec([{"name": "http", "containerPort": 8200}], 8200, args))
    assert out["draft"]["probes"] == {"readiness": {"path": "/readyz"}}
    assert "probe_port_changed" not in [w["code"] for w in out["warnings"]]


def test_import_without_probes_leaves_field_empty():
    spec = {"name": "x", "namespace": "ns", "labels": {}, "replicas": 1, "container": {"image": "img", "command": [],
            "args": ["--model", "/w/m"], "env": [], "resources": {}, "ports": []}, "volumes": []}
    assert build_recipe_draft(spec)["draft"]["probes"] is None


# ─── env ──────────────────────────────────────────────────────────────────────


def test_aggregated_env_renders_field_refs():
    dep = _dep(env={"PYTHONHASHSEED": "0", "POD_IP": "fieldRef:status.podIP", "ODD": "fieldRef:"})
    env = build_deployment(dep)["spec"]["template"]["spec"]["containers"][0]["env"]
    assert env == [
        {"name": "PYTHONHASHSEED", "value": "0"},
        {"name": "POD_IP", "valueFrom": {"fieldRef": {"fieldPath": "status.podIP"}}},
        {"name": "ODD", "value": "fieldRef:"},
    ]
