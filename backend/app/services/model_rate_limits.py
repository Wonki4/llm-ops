"""Which per-model rate limits apply to a call.

The inference gateway enforces them and the screens show them, both through ``pick``.
"""

import asyncio
import logging
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from time import monotonic

from app.clients.litellm import LiteLLMClient
from app.db.models.custom_model_rate_limit import CustomModelRateLimit

logger = logging.getLogger(__name__)

SCOPES = ("user", "team_user", "key", "team")

_KEY_HASH = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Caller:
    """Who a call belongs to. An empty string means it has none."""

    user_id: str
    team_id: str
    key_hash: str


def subject_error(scope: str, team_id: str, user_id: str, key_hash: str) -> str | None:
    """Why these columns cannot name a subject of ``scope``, or None."""
    allowed = {"user": {"user_id"}, "team_user": {"team_id", "user_id"}, "key": {"key_hash"}, "team": {"team_id"}}
    given = {k for k, v in (("team_id", team_id), ("user_id", user_id), ("key_hash", key_hash)) if v}
    if extra := given - allowed[scope]:
        return f"{', '.join(sorted(extra))} does not belong to scope {scope}"
    if scope == "team_user" and user_id and not team_id:
        return "a team member needs a team_id"
    if key_hash and not _KEY_HASH.fullmatch(key_hash):
        return "key_hash must be the key's SHA-256, not the key"
    return None


def _candidates(scope: str, caller: Caller) -> list[tuple[str, str, str]]:
    """Subjects as (team_id, user_id, key_hash), most specific first. Empty when the scope has no subject here."""
    team, user, key = caller.team_id, caller.user_id, caller.key_hash
    default = ("", "", "")
    if scope == "user":  # Personal keys only. A team key has the limits of its team.
        return [("", user, ""), default] if user and not team else []
    if scope == "team_user":
        return [(team, user, ""), (team, "", ""), default] if team and user else []
    if scope == "key":
        return [("", "", key), default] if key else []
    return [(team, "", ""), default] if team else []


def pick(rules: Iterable[CustomModelRateLimit], caller: Caller) -> dict[str, CustomModelRateLimit]:
    """The one rule per scope that applies to ``caller``. ``rules`` are those of a single model."""
    by_subject = {(r.scope, r.team_id, r.user_id, r.key_hash): r for r in rules}
    picked = {}
    for scope in SCOPES:
        for subject in _candidates(scope, caller):
            if rule := by_subject.get((scope, *subject)):
                picked[scope] = rule
                break
    return picked


def counted_as(scope: str, caller: Caller) -> str:
    """What the gateway counts under: one counter per subject, whichever rule set the limit."""
    return {
        "user": caller.user_id,
        "team_user": f"{caller.team_id}:{caller.user_id}",
        "key": caller.key_hash,
        "team": caller.team_id,
    }[scope]


@dataclass(frozen=True)
class Catalog:
    """What LiteLLM serves, by each of the names it takes for it."""

    models: frozenset[str] = frozenset()
    by_deployment_id: dict[str, str] = field(default_factory=dict)
    by_target: dict[str, list[str]] = field(default_factory=dict)  # litellm_params.model


_CATALOG_TTL = 60
_CATALOG_RETRY = 5
_catalog = Catalog()
_read_again_at = float("-inf")

# How LiteLLM lists a model to Claude Code (``proxy/common_utils/model_listing_utils.py``). It turns
# such a name back before it routes a call.
_PICKER_PREFIX = "claude-router-"
_LONG_CONTEXT = "[1m]"

# The longest model name of a rule, up to 4 bytes per character, in hex and with both marks.
MAX_CALLED_NAME = len(_PICKER_PREFIX) + 256 * 4 * 2 + len(_LONG_CONTEXT)


def _read(rows: list[dict]) -> Catalog:
    by_id, by_target = {}, defaultdict(set)
    for row in rows:
        if deployment := (row.get("model_info") or {}).get("id"):
            by_id[deployment] = row["model_name"]
        if target := (row.get("litellm_params") or {}).get("model"):
            by_target[target].add(row["model_name"])
    return Catalog(frozenset(r["model_name"] for r in rows), by_id, {t: sorted(m) for t, m in by_target.items()})


def _forms(name: str) -> list[str]:
    """The name as given, and what is left of it without the marks for Claude Code."""
    plain = name[: -len(_LONG_CONTEXT)] if name.lower().endswith(_LONG_CONTEXT) else name
    forms = [name, plain]
    if plain.startswith(_PICKER_PREFIX):
        try:
            forms.append(bytes.fromhex(plain.removeprefix(_PICKER_PREFIX)).decode())
        except ValueError:
            pass
    return list(dict.fromkeys(forms))


async def called_models(litellm: LiteLLMClient, name: str) -> list[str]:
    """The models a request may mean by ``name``, most likely first.

    LiteLLM also takes a deployment's id, its model string, and the names it shows to Claude
    Code. A name it does not list may be an alias, so every form of that may have rules.
    """
    global _catalog, _read_again_at
    if monotonic() >= _read_again_at:
        ttl = _CATALOG_TTL
        try:
            # The gateway waits for this answer before it forwards a call.
            _catalog = _read(await asyncio.wait_for(litellm.get_model_info(), timeout=2))
        except Exception:
            logger.warning("Could not read the models from LiteLLM, using the last known ones", exc_info=True)
            ttl = _CATALOG_RETRY
        _read_again_at = monotonic() + ttl
    forms = _forms(name)
    for form in forms:
        if form in _catalog.models:
            return [form]
        if form in _catalog.by_deployment_id:
            return [_catalog.by_deployment_id[form]]
    return _catalog.by_target.get(name) or forms
