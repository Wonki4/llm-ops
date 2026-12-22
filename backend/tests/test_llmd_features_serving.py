from types import SimpleNamespace

import pytest

from app.services import llmd_features


def _recipe(**kw):
    defaults = dict(
        engine="vllm", engine_args=None, vllm_extra_args=None, runtime=None, model_path="/m"
    )
    return SimpleNamespace(**{**defaults, **kw})


def _precise():
    r = {"features": {"load_balance": {}, "prefix_cache": {}, "precise_prefix_cache": {"block_size": 64}}}
    return llmd_features.normalize_router(r, mode="aggregated", engine="vllm", feature_set="router-v1")


def test_precise_fills_kv_events_ports_and_flags():
    rec = _recipe()
    llmd_features.apply_serving_requirements(rec, _precise())
    assert rec.runtime["kv_events"] == {"endpoint": "tcp://*:5556", "replay_endpoint": "tcp://*:5559"}
    assert rec.runtime["extra_ports"] == {"kv-events": 5556, "kv-replay": 5559}
    assert rec.engine_args == {"block-size": 64, "enable-scale-out": True}


@pytest.mark.parametrize(
    "kw",
    [
        {"engine": "sglang"},
        {"engine_args": {"block-size": 16}},
        {"vllm_extra_args": ["--block-size=32"]},
        {"runtime": {"kv_events": {"endpoint": "tcp://*:6000"}}},
        {"runtime": {"kv_events": {"endpoint": "tcp://*:5556", "replay_endpoint": "tcp://*:6001"}}},
    ],
)
def test_precise_rejects_conflicts(kw):
    with pytest.raises(ValueError):
        llmd_features.apply_serving_requirements(_recipe(**kw), _precise())


def test_block_size_message_names_expected_value():
    with pytest.raises(ValueError, match="--block-size must match precise_prefix_cache block_size 64"):
        llmd_features.apply_serving_requirements(_recipe(engine_args={"block-size": 16}), _precise())


def test_matching_block_size_accepts_int_or_str():
    for value in (64, "64"):
        rec = _recipe(engine_args={"block-size": value})
        llmd_features.apply_serving_requirements(rec, _precise())
        assert rec.engine_args["block-size"] == value
    rec = _recipe(vllm_extra_args=["--block-size", "64"])
    llmd_features.apply_serving_requirements(rec, _precise())
    assert "block-size" not in rec.engine_args


def test_existing_runtime_values_are_kept_and_extended():
    rec = _recipe(
        runtime={
            "shm_size_gi": 8,
            "kv_events": {"endpoint": "tcp://*:5556", "topic": "t"},
            "extra_ports": {"metrics": 9100},
        }
    )
    llmd_features.apply_serving_requirements(rec, _precise())
    assert rec.runtime["shm_size_gi"] == 8
    assert rec.runtime["kv_events"] == {"endpoint": "tcp://*:5556", "topic": "t"}
    assert rec.runtime["extra_ports"] == {"metrics": 9100, "kv-events": 5556, "kv-replay": 5559}


def test_turning_precise_off_keeps_values_and_saves_again():
    rec = _recipe()
    llmd_features.apply_serving_requirements(rec, _precise())
    off = llmd_features.default_router("aggregated", "router-v1")
    llmd_features.apply_serving_requirements(rec, off)
    assert rec.engine_args["block-size"] == 64 and rec.runtime["kv_events"]


def test_feature_off_does_nothing_even_for_non_vllm():
    rec = _recipe(engine="sglang")
    llmd_features.apply_serving_requirements(rec, llmd_features.default_router("aggregated", "router-v1"))
    assert rec.runtime is None and rec.engine_args is None
