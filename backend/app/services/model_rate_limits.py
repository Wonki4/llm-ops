"""Which per-model rate limits apply to a call.

The inference gateway enforces them and the screens show them, both through ``pick``.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.db.models.custom_model_rate_limit import CustomModelRateLimit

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
