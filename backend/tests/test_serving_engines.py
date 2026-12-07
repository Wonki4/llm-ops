"""Serving engine catalogue, engine_args rendering, and launch helpers."""

import types

import pytest

from app.api.benchmarks import _serving_snapshot
from app.db.models.custom_model_deployment import CustomModelDeployment
from app.db.models.custom_serving_recipe import CustomServingRecipe
from app.services.benchmark_serving import build_ephemeral_deployment
from app.services.model_deployment_manifests import build_deployment, build_service
from app.services.serving_engines import (
    DEFAULT_ACCESS_LOG_EXCLUDE_PATHS,
    access_log_filter_args,
    container_launch,
    default_image,
    engine_of,
    render_engine_args,
    serve_argv,
    serving_port,
    validate_engine_args,
    validate_port_flag,
)

VLLM_LOG_FILTER = "--disable-access-log-for-endpoints=/health,/metrics,/v1/models"
SGLANG_LOG_FILTER = ["--uvicorn-access-log-exclude-prefixes", *DEFAULT_ACCESS_LOG_EXCLUDE_PATHS]
# On by default: the cached-token count in usage.prompt_tokens_details.
VLLM_CACHE = "--enable-prompt-tokens-details"
SGLANG_CACHE = "--enable-cache-report"


def test_engine_columns_exist_on_both_tables():
    for model in (CustomServingRecipe, CustomModelDeployment):
        cols = model.__table__.columns
        assert cols["engine"].nullable is False
        assert cols["engine"].server_default.arg == "vllm"
        assert cols["engine_args"].nullable is True


def _dep(**kw):
    base = dict(
        model_name="m", namespace="ns", image="img", replicas=1, gpu_count=1,
        gpu_resource_key="nvidia.com/gpu", cpu_request=None, cpu_limit=None,
        memory_request=None, memory_limit=None, node_selector=None, tolerations=None,
        storages=[], model_path="/models/m", vllm_extra_args=None,
        env=None, ingress_host="h", ingress_path="/", ingress_class="nginx",
        engine="vllm", engine_args=None,
    )
    base.update(kw)
    return types.SimpleNamespace(**base)


def _container(manifest: dict) -> dict:
    return manifest["spec"]["template"]["spec"]["containers"][0]


def test_render_engine_args_sorted_and_typed():
    args = {
        "tp-size": 4, "dtype": "bfloat16", "trust-remote-code": True,
        "disable-radix-cache": False, "served-model-name": "", "mem-fraction-static": 0.88,
    }
    assert render_engine_args(args) == [
        "--dtype", "bfloat16", "--mem-fraction-static", "0.88", "--tp-size", "4", "--trust-remote-code",
    ]


def test_render_engine_args_empty():
    assert render_engine_args(None) == []
    assert render_engine_args({}) == []
    assert render_engine_args({"max-num-seqs": 0}) == ["--max-num-seqs", "0"]


def test_engine_of_defaults_to_vllm():
    assert engine_of(types.SimpleNamespace()) == "vllm"
    assert engine_of(types.SimpleNamespace(engine=None)) == "vllm"
    assert engine_of(types.SimpleNamespace(engine="sglang")) == "sglang"
    # Mock rows (MagicMock attributes) and unknown strings fall back to vLLM.
    assert engine_of(types.SimpleNamespace(engine=object())) == "vllm"
    assert engine_of(types.SimpleNamespace(engine="tgi")) == "vllm"


def test_default_image_per_engine():
    assert default_image("vllm") == "vllm/vllm-openai:latest"
    assert default_image("sglang") == "lmsysorg/sglang:latest"


def test_validate_engine_args():
    assert validate_engine_args(None) is None
    assert validate_engine_args({"tp-size": 4, "dtype": "auto", "x": True, "f": 0.5}) == {
        "tp-size": 4, "dtype": "auto", "x": True, "f": 0.5,
    }
    for bad in ({"--tp-size": 4}, {"TP": 4}, {"a b": 1}, {"-x": 1}):
        with pytest.raises(ValueError):
            validate_engine_args(bad)
    with pytest.raises(ValueError):
        validate_engine_args({"tp-size": [4]})


def test_vllm_container_matches_legacy_args():
    c = _container(build_deployment(_dep(vllm_extra_args=["--max-model-len", "8192"])))
    assert c["name"] == "vllm"
    assert "command" not in c
    assert c["args"] == [
        "--model", "/models/m", "--port", "8000", VLLM_CACHE, "--max-model-len", "8192", VLLM_LOG_FILTER,
    ]


def test_vllm_container_engine_args_before_extra_args():
    c = _container(build_deployment(_dep(engine_args={"tensor-parallel-size": 2}, vllm_extra_args=["--x"])))
    assert c["args"] == [
        "--model", "/models/m", "--port", "8000", VLLM_CACHE, "--tensor-parallel-size", "2", "--x", VLLM_LOG_FILTER,
    ]


def test_sglang_container_sets_command_and_model_path():
    c = _container(build_deployment(_dep(
        engine="sglang", engine_args={"tp-size": 2}, vllm_extra_args=["--log-level", "info"],
    )))
    assert c["name"] == "sglang"
    assert c["command"] == ["python3", "-m", "sglang.launch_server"]
    assert c["args"] == [
        "--model-path", "/models/m", "--host", "0.0.0.0", "--port", "8000",
        SGLANG_CACHE, "--enable-metrics", "--tp-size", "2", "--log-level", "info", *SGLANG_LOG_FILTER,
    ]
    assert c["readinessProbe"]["httpGet"] == {"path": "/health", "port": 8000}


def test_container_launch_in_memory_row_without_engine_is_vllm():
    dep = _dep()
    del dep.engine
    del dep.engine_args
    command, args = container_launch(dep)
    assert command is None
    assert args == ["--model", "/models/m", "--port", "8000", VLLM_CACHE, VLLM_LOG_FILTER]


def test_serve_argv_vllm_matches_legacy():
    assert serve_argv(_dep(vllm_extra_args=["--a"]), 8000) == [
        "vllm", "serve", "/models/m", "--port", "8000", VLLM_CACHE, "--a", VLLM_LOG_FILTER,
    ]


def test_serve_argv_sglang():
    assert serve_argv(_dep(engine="sglang", engine_args={"tp-size": 2}), 8000) == [
        "python3", "-m", "sglang.launch_server", "--model-path", "/models/m",
        "--host", "0.0.0.0", "--port", "8000", SGLANG_CACHE, "--enable-metrics", "--tp-size", "2", *SGLANG_LOG_FILTER,
    ]


@pytest.mark.parametrize(("structured", "extra", "expected"), [
    (None, [], 1),
    ({"enable-metrics": False}, [], 0),
    ({"enable-metrics": True}, ["--enable-metrics"], 1),
    ({"enable-metrics": False}, ["--enable-metrics", "--enable-metrics"], 1),
])
def test_sglang_metrics_default_and_overrides(structured, extra, expected):
    dep = _dep(engine="sglang", engine_args=structured, vllm_extra_args=extra)
    assert container_launch(dep)[1].count("--enable-metrics") == expected
    assert serve_argv(dep).count("--enable-metrics") == expected


CACHE_DETAILS = {"vllm": VLLM_CACHE[2:], "sglang": SGLANG_CACHE[2:]}


@pytest.mark.parametrize("engine", ["vllm", "sglang"])
@pytest.mark.parametrize(("structured", "typed", "expected"), [
    (None, False, 1),  # a recipe saved before the default, and an API client that never set it
    (True, False, 1),
    (False, False, 0),  # turned off, for an engine image too old to know the switch
    (None, True, 1),  # already in the free-text args: not repeated
    (True, True, 1),
    (False, True, 1),  # a switch typed by hand wins over the structured opt-out
])
def test_cached_token_details_default_and_overrides(engine, structured, typed, expected):
    key = CACHE_DETAILS[engine]
    dep = _dep(
        engine=engine,
        engine_args=None if structured is None else {key: structured},
        vllm_extra_args=[f"--{key}"] if typed else None,
    )
    assert container_launch(dep)[1].count(f"--{key}") == expected
    assert serve_argv(dep).count(f"--{key}") == expected


def test_cached_token_switch_typed_in_the_free_text_args_keeps_its_place():
    """Recipes from the form carried the vLLM switch as a free-text line: they launch as before."""
    dep = _dep(
        engine_args={"gpu-memory-utilization": 0.9},
        vllm_extra_args=["--host=0.0.0.0", "--kv-cache-metrics", VLLM_CACHE],
    )
    assert container_launch(dep)[1] == [
        "--model", "/models/m", "--port", "8000", "--gpu-memory-utilization", "0.9",
        "--host=0.0.0.0", "--kv-cache-metrics", VLLM_CACHE, VLLM_LOG_FILTER,
    ]


@pytest.mark.parametrize("engine", ["vllm", "sglang"])
def test_access_log_filter_custom_paths_or_empty_list(engine):
    custom = _dep(engine=engine, runtime={"access_log_exclude_paths": ["/ready", "/metrics"]})
    disabled = _dep(engine=engine, runtime={"access_log_exclude_paths": []})
    expected = (
        ["--disable-access-log-for-endpoints=/ready,/metrics"]
        if engine == "vllm"
        else ["--uvicorn-access-log-exclude-prefixes", "/ready", "/metrics"]
    )
    assert container_launch(custom)[1][-len(expected):] == expected
    assert serve_argv(custom)[-len(expected):] == expected
    assert access_log_filter_args(engine, disabled.runtime, []) == []
    assert not any("access-log" in arg for arg in container_launch(disabled)[1])


@pytest.mark.parametrize("engine,manual", [
    ("vllm", ["--disable-access-log-for-endpoints=/ping"]),
    ("sglang", ["--uvicorn-access-log-exclude-prefixes", "/ping"]),
])
def test_manual_access_log_filter_is_not_duplicated(engine, manual):
    args = container_launch(_dep(engine=engine, vllm_extra_args=manual))[1]
    assert args[-len(manual):] == manual
    assert args.count(manual[0]) == 1


def test_ephemeral_deployment_copies_engine_and_args():
    base = _dep(engine="sglang", engine_args={"tp-size": 2, "dtype": "bfloat16"})
    eph = build_ephemeral_deployment(base, name="bench-x", namespace="ns", overrides=None)
    assert eph.engine == "sglang"
    assert eph.engine_args == {"tp-size": 2, "dtype": "bfloat16"}
    assert eph.engine_args is not base.engine_args  # copied, not shared


def test_ephemeral_deployment_engine_args_override():
    base = _dep(engine="vllm", engine_args={"tensor-parallel-size": 2})
    eph = build_ephemeral_deployment(
        base, name="bench-x", namespace="ns", overrides={"engine_args": {"tensor-parallel-size": 4}},
    )
    assert eph.engine_args == {"tensor-parallel-size": 4}


def test_serving_snapshot_records_engine():
    snap = _serving_snapshot(_dep(engine="sglang", engine_args={"tp-size": 2}))
    assert snap["engine"] == "sglang"
    assert snap["engine_args"] == {"tp-size": 2}
    assert _serving_snapshot(_dep())["engine"] == "vllm"


# ─── custom --port ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("extra", [["--port=9000"], ["--port", "9000"], ["--port=7000", "--port=9000"]])
def test_port_flag_moves_container_probes_and_service(extra):
    dep = _dep(vllm_extra_args=["--max-num-seqs=8", *extra], probes={"liveness": {}})
    assert serving_port(dep) == 9000
    _, args = container_launch(dep)
    assert args == ["--model", "/models/m", "--port", "9000", VLLM_CACHE, "--max-num-seqs=8", VLLM_LOG_FILTER]
    c = build_deployment(dep)["spec"]["template"]["spec"]["containers"][0]
    assert c["ports"] == [{"containerPort": 9000, "name": "http"}]
    assert c["readinessProbe"]["httpGet"]["port"] == 9000
    assert c["livenessProbe"]["httpGet"]["port"] == 9000
    assert build_service(dep)["spec"]["ports"][0] == {"name": "http", "port": 80, "targetPort": 9000, "protocol": "TCP"}


def test_port_from_engine_args_and_sglang_keeps_host():
    dep = _dep(engine="sglang", engine_args={"port": 30000})
    assert serving_port(dep) == 30000
    _, args = container_launch(dep)
    assert args == [
        "--model-path", "/models/m", "--host", "0.0.0.0", "--port", "30000",
        SGLANG_CACHE, "--enable-metrics", *SGLANG_LOG_FILTER,
    ]


def test_default_port_without_flag():
    dep = _dep()
    assert serving_port(dep) == 8000
    assert build_service(dep)["spec"]["ports"][0]["targetPort"] == 8000


def test_serve_argv_drops_user_port_for_the_bench_port():
    dep = _dep(vllm_extra_args=["--port=9000", "--max-num-seqs=8"])
    assert serve_argv(dep, port=8000) == [
        "vllm", "serve", "/models/m", "--port", "8000", VLLM_CACHE, "--max-num-seqs=8", VLLM_LOG_FILTER,
    ]


@pytest.mark.parametrize("bad", [["--port=abc"], ["--port=0"], ["--port=70000"], ["--port"]])
def test_invalid_port_flag_rejected(bad):
    with pytest.raises(ValueError):
        validate_port_flag(bad)
    with pytest.raises(ValueError):
        validate_engine_args({"port": bad[0].partition("=")[2] or "x"})


# ─── KV-event ports (--kv-events-config) ─────────────────────────────────────

_KV_CFG = (
    '{"enable_kv_cache_events":true,"publisher":"zmq","endpoint":"tcp://*:5556",'
    '"replay_endpoint":"tcp://*:5559","topic":"kv@$(POD_IP)@m"}'
)
_KV_PORTS = [
    {"containerPort": 5556, "name": "kv-events", "protocol": "TCP"},
    {"containerPort": 5559, "name": "kv-replay", "protocol": "TCP"},
]


@pytest.mark.parametrize(
    "extra",
    [
        [f"--kv-events-config={_KV_CFG}"],
        ["--kv-events-config", _KV_CFG],
        [f"--kv_events_config={_KV_CFG}"],
        ["--kv-events-config.endpoint=tcp://*:5556", "--kv-events-config.replay_endpoint=tcp://*:5559"],
    ],
)
def test_kv_events_config_adds_container_ports(extra):
    c = _container(build_deployment(_dep(vllm_extra_args=extra)))
    assert c["ports"] == [{"containerPort": 8000, "name": "http"}, *_KV_PORTS]
    svc = build_service(_dep(vllm_extra_args=extra))
    assert [p["targetPort"] for p in svc["spec"]["ports"]] == [8000]  # subscribers dial the pod IP


def test_kv_events_config_from_engine_args():
    c = _container(build_deployment(_dep(engine_args={"kv-events-config": _KV_CFG})))
    assert c["ports"][1:] == _KV_PORTS


@pytest.mark.parametrize(
    "cfg",
    [
        '{"enable_kv_cache_events":true,"publisher":"zmq"}',  # implicit default endpoint is not declared
        '{"endpoint":"tcp://epp.ns.svc:5557"}',  # connects out to a central subscriber
        "not-json",
    ],
)
def test_kv_events_config_without_bound_ports(cfg):
    c = _container(build_deployment(_dep(vllm_extra_args=[f"--kv-events-config={cfg}"])))
    assert c["ports"] == [{"containerPort": 8000, "name": "http"}]


def test_kv_events_port_clashing_with_serving_port_is_not_duplicated():
    extra = ["--port=5556", '--kv-events-config={"endpoint":"tcp://*:5556","replay_endpoint":"tcp://*:5559"}']
    c = _container(build_deployment(_dep(vllm_extra_args=extra)))
    assert c["ports"] == [{"containerPort": 5556, "name": "http"}, _KV_PORTS[1]]


def test_runtime_extra_ports_render_before_kv_event_ports():
    dep = _dep(
        runtime={"extra_ports": {"metrics": 9100, "kv-events": 5556}},
        vllm_extra_args=['--kv-events-config={"endpoint":"tcp://*:5556","replay_endpoint":"tcp://*:5559"}'],
    )
    assert _container(build_deployment(dep))["ports"] == [
        {"containerPort": 8000, "name": "http"},
        {"containerPort": 9100, "name": "metrics", "protocol": "TCP"},
        {"containerPort": 5556, "name": "kv-events", "protocol": "TCP"},
        {"containerPort": 5559, "name": "kv-replay", "protocol": "TCP"},
    ]


@pytest.mark.parametrize(
    "extra_ports",
    [{"http": 9000}, {"nixl": 9000}, {"Metrics": 9000}, {"a-very-long-port-name": 9000}, {"123": 9000}, {"m": 0}],
)
def test_runtime_extra_ports_rejects_bad_entries(extra_ports):
    from app.services.pd_serving import validate_runtime

    with pytest.raises(ValueError):
        validate_runtime({"extra_ports": extra_ports})


def test_runtime_extra_ports_empty_is_dropped():
    from app.services.pd_serving import validate_runtime

    assert validate_runtime({"extra_ports": {}}) is None
    assert validate_runtime({"extra_ports": {"metrics": "9100"}}) == {"extra_ports": {"metrics": 9100}}
