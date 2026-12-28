"""Which per-model rate limits apply to a call.

The screens show them through ``pick``. The inference gateway keeps a copy of all rules and
picks in the same way (``Rules.subjects`` in its ``limit_rules.py``).
"""

import asyncio
import logging
from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from time import monotonic
from typing import NamedTuple, Protocol, TypeVar

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.litellm import LiteLLMClient
from app.services.group_values import largest
from app.services.personal_access import grant_entries

logger = logging.getLogger(__name__)

SCOPES = ("user", "team_user", "key", "team")


@dataclass(frozen=True)
class Caller:
    """Who a call belongs to. An empty string means it has none."""

    user_id: str
    team_id: str
    key_hash: str
    groups: tuple[str, ...] = ()  # the person's access groups


def _candidates(scope: str, caller: Caller) -> list[list[tuple[str, str, str, str]]]:
    """Whose rules may count, as (scope, team_id, user_id, key_hash), most specific first. Empty when the scope
    has no subject here. A group's rule is about one person, with the name of the group in the team_id. Those of
    all their groups are together: the largest counts.
    """
    team, user, key = caller.team_id, caller.user_id, caller.key_hash
    default = [(scope, "", "", "")]
    if scope == "user":  # Personal keys only. A team key has the limits of its team.
        groups = [("group", name, "", "") for name in caller.groups]
        return [[(scope, "", user, "")], groups, default] if user and not team else []
    if scope == "team_user":
        return [[(scope, team, user, "")], [(scope, team, "", "")], default] if team and user else []
    if scope == "key":
        return [[(scope, "", "", key)], default] if key else []
    return [[(scope, team, "", "")], default] if team else []


class Rule(Protocol):
    """A rate limit or a budget. Both name whom they are for in the same way."""

    scope: str
    team_id: str
    user_id: str
    key_hash: str


R = TypeVar("R", bound=Rule)


def pick(rules: Iterable[R], caller: Caller, outside: Collection[str] = ()) -> dict[str, R]:
    """The one rule per scope that applies to ``caller``. ``rules`` are those of a single model.

    ``outside`` are the groups that take this model out of the total, which count first. Rate limits do not say so.
    """
    by_subject = {(r.scope, r.team_id, r.user_id, r.key_hash): r for r in rules}
    picked = {}
    for scope in SCOPES:
        for subjects in _candidates(scope, caller):
            if found := [by_subject[subject] for subject in subjects if subject in by_subject]:
                picked[scope] = largest(found, outside)
                break
    return picked


def source_of(rule: Rule) -> str:
    """Why this rule applies: it is the default, a group's, the team's own for its members, or for this subject."""
    if rule.scope == "group":
        return "group"
    if rule.scope == "team_user" and rule.team_id and not rule.user_id:
        return "team"
    return "exception" if rule.team_id or rule.user_id or rule.key_hash else "default"


async def team_names(litellm_db: AsyncSession, team_ids: set[str]) -> dict[str, str | None]:
    """The alias of each team."""
    if not team_ids:
        return {}
    rows = await litellm_db.execute(
        text('SELECT team_id, team_alias FROM "LiteLLM_TeamTable" WHERE team_id = ANY(:ids)'), {"ids": list(team_ids)}
    )
    return {r.team_id: r.team_alias for r in rows}


async def keys_named(litellm_db: AsyncSession, hashes: set[str]) -> dict[str, tuple[str | None, str | None]]:
    """(alias, owner) by key hash."""
    if not hashes:
        return {}
    rows = await litellm_db.execute(
        text('SELECT token, key_alias, user_id FROM "LiteLLM_VerificationToken" WHERE token = ANY(:ids)'),
        {"ids": list(hashes)},
    )
    return {r.token: (r.key_alias, r.user_id) for r in rows}


class Owner(NamedTuple):
    """Whose a key is. An empty string means it has none."""

    user_id: str
    team_id: str
    groups: tuple[str, ...] = ()  # for a personal key what the person was given: access groups, single models too


async def key_owners(litellm_db: AsyncSession, key_hashes: list[str]) -> dict[str, Owner]:
    """The owner of each key. Keys LiteLLM does not know are left out."""
    rows = await litellm_db.execute(
        text(
            # Joined, as with "= ANY" Postgres reads the whole table for 1,000 keys.
            "SELECT k.token, k.user_id, k.team_id, u.models FROM unnest(CAST(:tokens AS text[])) AS asked(token) "
            'JOIN "LiteLLM_VerificationToken" k ON k.token = asked.token '
            """LEFT JOIN "LiteLLM_UserTable" u ON u.user_id = k.user_id AND coalesce(k.team_id, '') = ''"""
        ),
        {"tokens": key_hashes},
    )
    return {r.token: Owner(r.user_id or "", r.team_id or "", tuple(grant_entries(r.models))) for r in rows}


@dataclass(frozen=True)
class Names:
    """What LiteLLM serves, by each of the names it takes for it. The gateway finds a call's rules with them."""

    models: list[str] = field(default_factory=list)
    by_deployment_id: dict[str, str] = field(default_factory=dict)
    by_target: dict[str, list[str]] = field(default_factory=dict)  # litellm_params.model
    aliases: dict[str, list[str]] = field(default_factory=dict)  # by deployment id: the other names of its model


@dataclass(frozen=True)
class Served:
    names: Names
    deployments: list[dict]  # as LiteLLM's /model/info lists them


_SERVED_TTL = 20
_SERVED_RETRY = 5
_served: Served | None = None
_read_again_at = float("-inf")


def _read(rows: list[dict]) -> Names:
    """LiteLLM lists its aliases after the models, with the deployments of the model that each stands for."""
    by_id, aliases, by_target = {}, defaultdict(list), defaultdict(set)
    for row in rows:
        name = row["model_name"]
        if deployment := (row.get("model_info") or {}).get("id"):
            if by_id.setdefault(deployment, name) != name:
                aliases[deployment].append(name)
        if target := (row.get("litellm_params") or {}).get("model"):
            by_target[target].add(name)
    targets = {target: sorted(names) for target, names in by_target.items()}
    return Names(sorted({row["model_name"] for row in rows}), by_id, targets, dict(aliases))


async def served_models(litellm: LiteLLMClient, *, fresh: bool = False) -> Served | None:
    """None until LiteLLM has answered once, so that nobody takes that for an empty list.

    ``fresh`` is for a screen where they may have changed a moment ago.
    """
    global _served, _read_again_at
    if fresh or monotonic() >= _read_again_at:
        ttl = _SERVED_TTL
        try:
            # The gateway may hold calls back until it has this answer.
            rows = await asyncio.wait_for(litellm.get_model_info(), timeout=2)
            _served = Served(_read(rows), rows)
        except Exception:
            logger.warning("Could not read the models from LiteLLM, using the last known ones", exc_info=True)
            ttl = _SERVED_RETRY
        _read_again_at = monotonic() + ttl
    return _served
