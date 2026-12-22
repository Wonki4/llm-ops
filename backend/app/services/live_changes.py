"""Engine image and argument changes made to a Deployment in the cluster, outside the portal.

A Deployment the portal applied carries a record of its engine container (``engine_record``).
The live container is compared with that record. A Deployment whose applied record is not
known (one from before the record existed, or one put back to an older revision that the
record's hash cannot place) is compared with the current rendering instead, and only in what
that rendering cannot have changed by itself: the image and the flags the user set.
"""

import hashlib
import logging
from collections.abc import Callable
from functools import partial

from fastapi import HTTPException

from app.services import engine_record as er
from app.services import pd_serving
from app.services.model_deployment_manifests import build_all, k8s_resource_names
from app.services.serving_engines import render_engine_args, split_port

logger = logging.getLogger(__name__)

MAIN = "main"
_POOL_ORDER = (MAIN, *pd_serving.ROLES)
_CONFLICT = (
    "The deployment was changed in the cluster outside the portal; import or discard those changes in the portal first"
)


def pool_deployments(dep) -> dict[str, str]:
    """Pool to Deployment name: ``main`` for an aggregated serving, the two roles for P/D."""
    names = k8s_resource_names(dep)
    if pd_serving.is_pd(dep):
        return {role: names[f"{role}_deployment"] for role in pd_serving.ROLES}
    return {MAIN: names["deployment"]}


async def read_live(k8s, dep) -> dict[str, dict | None]:
    return {pool: await k8s.read_deployment(dep.namespace, name) for pool, name in pool_deployments(dep).items()}


def _user_keys(dep, pool: str) -> set[str]:
    """Flag keys that come from the row. Every other rendered flag is the renderer's own."""
    if pool == MAIN:
        engine_args, extra = getattr(dep, "engine_args", None), list(dep.vllm_extra_args or [])
    else:
        spec = pd_serving.role_view(dep, pool)
        engine_args, extra = spec.engine_args, spec.extra_args
    return set(er.normalize(render_engine_args(engine_args) + extra)[0])


def rendered_records(dep) -> dict[str, dict]:
    """Each pool's engine record as the portal renders it now; empty when the row cannot render."""
    try:
        # The engine record covers the engine container only, so the decode sidecar image is not needed.
        manifests = {m["metadata"]["name"]: m for m in build_all(dep)}
        return {
            pool: er.parse_record(manifests[name]["metadata"]["annotations"][er.ANNOTATION])
            for pool, name in pool_deployments(dep).items()
        }
    except Exception as e:  # a row that cannot render has nothing to be compared with
        logger.debug("deployment %s does not render, live changes not compared: %s", dep.model_name, e)
        return {}


def applied_record(state: dict, rendering: Callable[[], dict | None]) -> dict | None:
    """What the portal last applied to this Deployment's engine container, None when not known.

    It is the record on the Deployment. After ``kubectl rollout undo`` that record is an older
    apply's, the same as the container, and only the hash label still names the last one: then
    the applied record is the current rendering, when the hash names it. It does not when the
    row or the renderer changed since that apply.
    """
    record = er.parse_record(state.get("applied_engine"))
    mark = state.get("applied_engine_hash")
    if mark is None or (record is not None and er.record_hash(record) == mark):
        return record  # a record without a hash is from before the hash was written
    current = rendering()
    return current if current is not None and er.record_hash(current) == mark else None


def _listening_port_only(record: dict) -> dict:
    """``record`` with only its last ``--port``, the one the server listens on. Until 2026-10-29
    the renderer put its own ``--port`` ahead of one the row set, and such a Deployment still runs."""
    rest, port = split_port(list(record.get("args") or []))
    return record if port is None else {**record, "args": [*rest, "--port", port]}


def detect(dep, live: dict[str, dict | None]) -> dict | None:
    """``{basis, live_hash, pools: {pool: difference}}`` for the pools that differ, else None.

    ``live`` maps a pool to its Deployment read. A pool that is missing, or whose read carries
    no engine containers, is not compared.
    """
    pools: dict[str, dict] = {}
    basis = "applied"
    rendered: dict[str, dict] | None = None

    def rendering(pool: str) -> dict | None:
        nonlocal rendered
        if rendered is None:
            rendered = rendered_records(dep)
        return rendered.get(pool)

    for pool in _POOL_ORDER:
        state = live.get(pool)
        if not state or not state.get("engine_records"):
            continue
        record = applied_record(state, partial(rendering, pool))
        if record is not None:
            found = er.diff_records(record, state["engine_records"].get(record["container"], {}))
        else:
            record = rendering(pool)
            if record is None:
                continue
            flags = set(er.normalize(record["args"])[0])
            found = er.diff_records(
                record,
                _listening_port_only(state["engine_records"].get(record["container"], {})),
                ignore_keys=frozenset(flags - _user_keys(dep, pool)),
                compare_command=False,
                compare_others=False,
            )
            if found:
                basis = "rendered"
        if found:
            pools[pool] = found
    if not pools:
        return None
    return {
        "basis": basis,
        "live_hash": hashlib.sha256(er.record_json(pools).encode()).hexdigest()[:16],
        "pools": pools,
    }


def summary(found: dict) -> str:
    """Which parts changed in which pool, without values: flag values can be secrets."""
    parts = []
    for pool in _POOL_ORDER:
        diff = found["pools"].get(pool)
        if not diff:
            continue
        keys = sorted({*diff.get("added", {}), *diff.get("removed", {}), *diff.get("changed", {})})
        items = [name for name in ("image", "command") if name in diff] + [f"--{key}" for key in keys]
        if "others" in diff:
            items.append("other arguments")
        parts.append(f"{pool}: {', '.join(items)}")
    return "; ".join(parts)


def conflict(found: dict, *, reveal: bool) -> HTTPException:
    """The refusal to overwrite live changes. ``reveal`` adds the values, for admins only."""
    detail = {"code": "live_changes", "message": _CONFLICT, "live_hash": found["live_hash"]}
    if reveal:
        detail["pools"] = found["pools"]
    return HTTPException(409, detail)
