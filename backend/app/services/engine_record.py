"""What the portal last applied to a Deployment's engine container, and how it differs from the live one.

The record is kept as sent. Spelling differences (`--k=v` or `--k v`, `_` or `-`, flag order) are
removed only when two records are compared, so a later change to these rules never turns an old
record into an alarm.

The record is an annotation, and its hash a label beside it. ``kubectl rollout undo`` puts the
Deployment's annotations back with the pod template and leaves its labels, so after one the
record is an older apply's while the hash still names the last one.
"""

import hashlib
import json
import re

ANNOTATION = "llm-ops/applied-engine"
LABEL = "llm-ops/applied-engine-hash"

_NEGATIVE_NUMBER = re.compile(r"-(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?")
_KEYS = {"container", "image", "command", "args"}


def engine_record(container: dict) -> dict:
    return {
        "container": container.get("name"),
        "image": container.get("image"),
        "command": [str(t) for t in container.get("command") or []],
        "args": [str(t) for t in container.get("args") or []],
    }


def record_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def record_hash(record: dict) -> str:
    return hashlib.sha256(record_json(record).encode()).hexdigest()[:16]


def metadata_for(record: dict) -> dict:
    """The Deployment metadata that says ``record`` is what the portal applied."""
    return {"annotations": {ANNOTATION: record_json(record)}, "labels": {LABEL: record_hash(record)}}


def _strings(value) -> bool:
    return isinstance(value, list) and all(isinstance(t, str) for t in value)


def parse_record(text: str | None) -> dict | None:
    try:
        record = json.loads(text) if text else None
    except ValueError:
        return None
    if not isinstance(record, dict) or set(record) != _KEYS:
        return None
    if not isinstance(record["container"], str) or not isinstance(record["image"], str):
        return None
    return record if _strings(record["command"]) and _strings(record["args"]) else None


def flag_key(name: str) -> str:
    return name.lower().replace("_", "-")


def segments(args: list[str]) -> list[tuple[str | None, str | None, list[str]]]:
    """``(flag key, value, tokens)`` per flag occurrence and ``(None, None, [token])`` per token
    that belongs to no flag, in order. ``--`` ends the flags."""
    out: list[tuple[str | None, str | None, list[str]]] = []
    i = 0
    while i < len(args):
        token = args[i]
        i += 1
        if token == "--":
            out.extend((None, None, [t]) for t in args[i - 1 :])
            break
        if not token.startswith("--"):
            out.append((None, None, [token]))
            continue
        name, eq, value = token[2:].partition("=")
        tokens = [token]
        if not eq:
            value = None
            if i < len(args) and (not args[i].startswith("-") or _NEGATIVE_NUMBER.fullmatch(args[i])):
                value = args[i]
                tokens.append(value)
                i += 1
        out.append((flag_key(name), value, tokens))
    return out


def normalize(args: list[str]) -> tuple[dict[str, list[str | None]], list[str]]:
    """Split args into `{flag key: [value per occurrence]}` and the tokens that belong to no flag."""
    flags: dict[str, list[str | None]] = {}
    others: list[str] = []
    for key, value, tokens in segments(args):
        if key is None:
            others.extend(tokens)
        else:
            flags.setdefault(key, []).append(value)
    return flags, others


def _counts_alone(head: str) -> bool:
    """A short flag or a bare ``--`` says something with nothing behind it. A ``--key`` or the start does not."""
    return head == "--" or (head.startswith("-") and not head.startswith("--"))


def loose_groups(args: list[str]) -> list[tuple[str, tuple[str, ...]]]:
    """The tokens that belong to no flag, each group with what it follows: ``("--key", values)``
    for the values of a ``--key`` occurrence after its first, ``("-x", what follows)`` for a
    short flag, ``("", tokens)`` ahead of every flag and ``("--", the rest)`` after a bare
    ``--``. Behind another flag a token means something else, so a group is compared whole."""
    groups: list[tuple[str, list[str]]] = [("", [])]
    for key, _, tokens in segments(args):
        token = tokens[0]
        if groups[-1][0] == "--":
            groups[-1][1].append(token)
        elif key is not None:
            groups.append((f"--{key}", []))
        elif token.startswith("-") and not _NEGATIVE_NUMBER.fullmatch(token):
            groups.append((token, []))
        else:
            groups[-1][1].append(token)
    return [(head, tuple(found)) for head, found in groups if found or _counts_alone(head)]


def diff_records(
    base: dict,
    live: dict,
    *,
    ignore_keys: frozenset[str] = frozenset(),
    compare_command: bool = True,
    compare_others: bool = True,
) -> dict | None:
    """Group what `live` changed against `base`. An empty `live` is a container that is gone."""
    ignored = {flag_key(k) for k in ignore_keys}
    base_flags, base_others = normalize(base.get("args") or [])
    live_flags, live_others = normalize(live.get("args") or [])
    found: dict = {}
    if base.get("image") != live.get("image"):
        found["image"] = {"portal": base.get("image"), "cluster": live.get("image")}
    if compare_command and (base.get("command") or []) != (live.get("command") or []):
        found["command"] = {"portal": base.get("command") or [], "cluster": live.get("command") or []}
    added = {k: v for k, v in live_flags.items() if k not in base_flags and k not in ignored}
    removed = {k: v for k, v in base_flags.items() if k not in live_flags and k not in ignored}
    changed = {
        k: {"portal": v, "cluster": live_flags[k]}
        for k, v in base_flags.items()
        if k in live_flags and live_flags[k] != v and k not in ignored
    }
    for name, group in (("added", added), ("removed", removed), ("changed", changed)):
        if group:
            found[name] = group
    if compare_others and base_others != live_others:
        found["others"] = {"portal": base_others, "cluster": live_others}
    return found or None


def without_record(manifests: list[dict]) -> list[dict]:
    """Copies without the record and its hash, for diffs a person reads: they repeat the container."""
    out = []
    for manifest in manifests:
        metadata = manifest.get("metadata") or {}
        if manifest.get("kind") == "Deployment":
            for field, key in (("annotations", ANNOTATION), ("labels", LABEL)):
                if key in (metadata.get(field) or {}):
                    metadata = {**metadata, field: {k: v for k, v in metadata[field].items() if k != key}}
            if metadata is not manifest.get("metadata"):
                manifest = {**manifest, "metadata": metadata}
        out.append(manifest)
    return out
