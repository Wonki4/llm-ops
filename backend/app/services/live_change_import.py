"""Turn engine changes made in the cluster into this deployment's own settings.

Pure. ``import_updates`` gives the row updates for a detected change; ``unexpressed`` names
the changed parts the updated row still would not render. The caller refuses the import
while anything is left, so an import never records a value the next apply would not reproduce.

Where a change goes: the image and single-valued flags into the structured fields, flags
given more than once into the free-text args (a structured arg holds one value), each on
the level the change was made: the row, or the pool for prefill/decode.

A token that belongs to no flag means what it means by where it stands: ``b=/b`` in
``--lora-modules a=/a b=/b`` is that flag's second value. The import keeps such tokens only
where the row's free-text args hold them together with what they follow, and is refused when
one would end up behind another flag.
"""

from collections import Counter
from functools import partial

from app.services import engine_record as er
from app.services import live_changes as lc
from app.services import pd_serving
from app.services.recipe_import import _coerce
from app.services.serving_engines import validate_engine_args


class Unexpressible(ValueError):  # noqa: N818 - a refusal with reasons, named for what it says
    """Changed parts that no setting of the deployment can express, as ``"<pool>: <part>"``."""

    def __init__(self, items: list[str]):
        super().__init__("; ".join(items))
        self.items = items


def token_value(token: str | None) -> str | int | float | bool:
    """The structured value of a flag's argv value: True for a bare flag, a number only when
    it prints back the same (``1e3`` and ``007`` stay text, or the next apply would change them)."""
    if token is None:
        return True
    value = _coerce(token)
    return value if str(value) == token else token


def _fits_engine_args(key: str, token: str | None) -> bool:
    if token == "":  # an empty structured value is not rendered at all
        return False
    try:
        validate_engine_args({key: token_value(token)})
    except ValueError:
        return False
    return True


def _without_flag(args: list[str], key: str) -> list[str]:
    return [t for found, _, tokens in er.segments(args) if found != key for t in tokens]


def _loose(args: list[str]) -> list[str]:
    return er.normalize(args)[1]


def _subtract(tokens: list[str], remove: list[str]) -> list[str]:
    """``tokens`` in order, without one occurrence of each of ``remove``."""
    left = list(remove)
    out = []
    for token in tokens:
        if token in left:
            left.remove(token)
        else:
            out.append(token)
    return out


def _extra_args(row, pool: str) -> list[str]:
    """Every free-text arg the row gives this pool: the row's, the pool's, its P/D settings'."""
    if pool == lc.MAIN:
        return list(row.vllm_extra_args or [])
    return list(pd_serving.role_view(row, pool).extra_args)


def _wanted_loose(row, pool: str, rendered: dict, cluster: list[str]) -> list[str]:
    """The cluster's loose tokens the row has to give: all but the ones the renderer adds itself."""
    own = _subtract(_loose(rendered["args"]), _loose(_extra_args(row, pool)))
    return _subtract(cluster, own)


def _import_level(row, pool: str, diff: dict, source: dict, inherited: dict, rendered: dict | None) -> dict:
    """The level's ``image`` / ``engine_args`` / ``vllm_extra_args`` that the difference changes.

    ``source`` is the level as stored (the row, or the pool's config); ``inherited`` the
    structured args a pool gets from the row, which it can only turn off.
    """
    engine_args = dict(source.get("engine_args") or {})
    extra = list(source.get("vllm_extra_args") or [])
    changed = {**diff.get("added", {}), **{k: v["cluster"] for k, v in diff.get("changed", {}).items()}}
    for key, values in changed.items():
        extra = _without_flag(extra, key)
        if len(values) == 1 and _fits_engine_args(key, values[0]):
            engine_args[key] = token_value(values[0])
            continue
        engine_args.pop(key, None)
        if inherited.get(key) not in (None, False, ""):
            engine_args[key] = False
        extra += [t for v in values for t in ([f"--{key}"] if v is None else [f"--{key}", v])]
    for key in diff.get("removed", {}):
        engine_args.pop(key, None)
        extra = _without_flag(extra, key)
        if inherited.get(key) not in (None, False, ""):
            engine_args[key] = False  # the pool turns off what the row sets for both
    if "others" in diff:
        if rendered is None:
            raise Unexpressible([f"{pool}: other arguments"])
        elsewhere = _subtract(_loose(_extra_args(row, pool)), _loose(extra))
        wanted = _subtract(_wanted_loose(row, pool, rendered, diff["others"]["cluster"]), elsewhere)
        extra = [t for key, _, tokens in er.segments(extra) if key is not None for t in tokens] + wanted
    out: dict = {}
    if "image" in diff and diff["image"]["cluster"] != source.get("image"):
        out["image"] = diff["image"]["cluster"]
    if engine_args != (source.get("engine_args") or {}):
        out["engine_args"] = engine_args
    if extra != list(source.get("vllm_extra_args") or []):
        out["vllm_extra_args"] = extra
    return out


def import_updates(dep, found: dict) -> dict:
    """Row updates (``image``, ``engine_args``, ``vllm_extra_args``, ``pd_config``; only what
    changes) that put the detected difference into this deployment.

    Raises ``Unexpressible`` for a changed command or a container that is gone.
    """
    pools = found["pools"]
    refused = [f"{pool}: command" for pool, diff in pools.items() if "command" in diff]
    gone = [pool for pool, diff in pools.items() if "image" in diff and diff["image"]["cluster"] is None]
    refused += [f"{pool}: image" for pool in gone]
    if refused:
        raise Unexpressible(refused)
    rendered = lc.rendered_records(dep)
    updates: dict = {}
    config = dict(dep.pd_config or {})
    for pool, diff in pools.items():
        if pool == lc.MAIN:
            source = {"image": dep.image, "engine_args": dep.engine_args, "vllm_extra_args": dep.vllm_extra_args}
            updates.update(_import_level(dep, pool, diff, source, {}, rendered.get(pool)))
            continue
        source = dict(config.get(pool) or {})
        changed = _import_level(dep, pool, diff, source, dict(dep.engine_args or {}), rendered.get(pool))
        if changed:
            config[pool] = {**source, **changed}
    if config != (dep.pd_config or {}):
        updates["pd_config"] = config
    return updates


def live_records(row, found: dict, live: dict[str, dict | None]) -> dict[str, dict | None]:
    """The live engine container of each changed pool, None when it cannot be told."""
    rendered = lc.rendered_records(row)
    out = {}
    for pool in found["pools"]:
        records = (live.get(pool) or {}).get("engine_records") or {}
        out[pool] = records.get(rendered[pool]["container"]) if pool in rendered else None
    return out


def _groups(args: list[str], keys: list[str]) -> tuple[list, Counter]:
    """The loose-token groups of ``args``: those behind one of ``keys``' flags in order, and a count of the rest."""
    behind = {f"--{key}" for key in keys}
    groups = er.loose_groups(args)
    return [g for g in groups if g[0] in behind], Counter(g for g in groups if g[0] not in behind)


def unexpressed(before, row, found: dict, live: dict[str, dict | None]) -> list[str]:
    """Changed parts ``row`` would not render as the cluster has them: ``"<pool>: image"``,
    ``"<pool>: --<key>"``, ``"<pool>: command"``, ``"<pool>: other arguments"``.

    ``before`` is the deployment as it is, ``row`` the same with the import's updates.
    """
    rendered = lc.rendered_records(row)
    current = lc.rendered_records(before)
    records = live_records(row, found, live)
    items = []
    for pool, diff in found["pools"].items():
        keys = sorted({*diff.get("added", {}), *diff.get("changed", {}), *diff.get("removed", {})})
        mine, theirs = rendered.get(pool), records[pool]
        if mine is None or theirs is None:  # nothing to compare with: nothing is known to be expressed
            parts = [name for name in ("image", "command") if name in diff] + [f"--{key}" for key in keys]
            items += [f"{pool}: {part}" for part in parts + ["other arguments"] * ("others" in diff)]
            continue
        if "image" in diff and mine["image"] != theirs["image"]:
            items.append(f"{pool}: image")
        if "command" in diff and mine["command"] != theirs["command"]:
            items.append(f"{pool}: command")
        mine_flags, theirs_flags = er.normalize(mine["args"])[0], er.normalize(theirs["args"])[0]
        held = set(er.loose_groups(_extra_args(row, pool)))  # what the free-text args keep together
        mine_own, mine_rest = _groups(mine["args"], keys)
        theirs_own, theirs_rest = _groups(theirs["args"], keys)
        for key in keys:
            later = [g for g in theirs_own if g[0] == f"--{key}"]  # the flag's values after its first
            same = [g for g in mine_own if g[0] == f"--{key}"] == later and all(g in held for g in later)
            if mine_flags.get(key) != theirs_flags.get(key) or not same:
                items.append(f"{pool}: --{key}")
        # Everything else moves in the row's rendering exactly as it moved in the cluster.
        was_rest = _groups((current.get(pool) or {}).get("args") or [], keys)[1]
        applied = lc.applied_record(live.get(pool) or {}, partial(current.get, pool))
        base_rest = _groups(applied["args"], keys)[1] if applied else theirs_rest
        gained, lost = mine_rest - was_rest, was_rest - mine_rest
        if (gained, lost) != (theirs_rest - base_rest, base_rest - theirs_rest) or not all(g in held for g in gained):
            items.append(f"{pool}: other arguments")
    return items
