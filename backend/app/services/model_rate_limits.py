"""Which per-model rate limits apply to a call.

The inference gateway enforces them and the screens show them, both through ``pick``.
"""

import asyncio
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from time import monotonic

from app.clients.litellm import LiteLLMClient
from app.db.models.custom_model_rate_limit import CustomModelRateLimit

logger = logging.getLogger(__name__)

SCOPES = ("user", "team_user", "key", "team")

_KEY_HASH = re.compile(r"[0-9a-z]{64}")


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
    if scope == "user":
        return [("", user, ""), default] if user else []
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


# Model names by deployment id, and when to read them again.
_NAMES_TTL = 60
_NAMES_RETRY = 5
_names_by_id: tuple[dict[str, str], float] = ({}, float("-inf"))


async def called_model(litellm: LiteLLMClient, name: str) -> str:
    """The model a request means. LiteLLM also takes a deployment's id in place of the model name."""
    global _names_by_id
    names, read_again_at = _names_by_id
    if monotonic() >= read_again_at:
        ttl = _NAMES_TTL
        try:
            # The gateway waits for this answer before it forwards a call.
            rows = await asyncio.wait_for(litellm.get_model_info(), timeout=2)
            names = {i: r["model_name"] for r in rows if (i := (r.get("model_info") or {}).get("id"))}
        except Exception:
            logger.warning("Could not read deployment ids from LiteLLM, using the last known ones", exc_info=True)
            ttl = _NAMES_RETRY
        _names_by_id = (names, monotonic() + ttl)
    return names.get(name, name)
