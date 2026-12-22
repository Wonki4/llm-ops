"""vLLM-side values a router feature needs from the recipe (no DB, no API)."""

from __future__ import annotations

from typing import Any

from app.services.serving_engines import flag_value

PRECISE = "precise_prefix_cache"
KV_EVENTS_PORT = 5556
KV_REPLAY_PORT = 5559
KV_EVENTS_ENDPOINT = f"tcp://*:{KV_EVENTS_PORT}"
KV_REPLAY_ENDPOINT = f"tcp://*:{KV_REPLAY_PORT}"


def _port(endpoint: str) -> str:
    return endpoint.rsplit(":", 1)[-1]


def _same_number(a: Any, b: Any) -> bool:
    try:
        return int(str(a).strip()) == int(str(b).strip())
    except ValueError:
        return False


def apply_serving_requirements(recipe, router: dict) -> None:
    """Fill ``recipe`` with what the enabled router features need, or raise ValueError.

    Only ``precise_prefix_cache`` has vLLM-side requirements. Turning a feature
    off never removes values that were filled earlier.
    """
    feature = (router.get("features") or {}).get(PRECISE)
    if feature is None:
        return
    if recipe.engine != "vllm":
        raise ValueError("precise_prefix_cache needs vLLM")
    block_size = feature["block_size"]

    runtime = dict(recipe.runtime or {})
    kv_events = runtime.get("kv_events")
    if kv_events is None:
        runtime["kv_events"] = {"endpoint": KV_EVENTS_ENDPOINT, "replay_endpoint": KV_REPLAY_ENDPOINT}
    else:
        endpoint = kv_events.get("endpoint") or KV_EVENTS_ENDPOINT
        if _port(endpoint) != str(KV_EVENTS_PORT):
            raise ValueError(f"precise_prefix_cache needs kv_events endpoint port {KV_EVENTS_PORT}")
        replay = kv_events.get("replay_endpoint")
        if replay and _port(replay) != str(KV_REPLAY_PORT):
            raise ValueError(f"precise_prefix_cache needs kv_events replay_endpoint port {KV_REPLAY_PORT}")
    runtime["extra_ports"] = {
        **(runtime.get("extra_ports") or {}),
        "kv-events": KV_EVENTS_PORT,
        "kv-replay": KV_REPLAY_PORT,
    }

    engine_args = dict(recipe.engine_args or {})
    extra = flag_value(list(recipe.vllm_extra_args or []), "--block-size")
    present = [v for v in (engine_args.get("block-size"), extra) if v not in (None, "")]
    if any(not _same_number(v, block_size) for v in present):
        raise ValueError(f"--block-size must match precise_prefix_cache block_size {block_size}")
    if not present:
        engine_args["block-size"] = block_size
    engine_args["enable-scale-out"] = True

    recipe.runtime = runtime
    recipe.engine_args = engine_args
