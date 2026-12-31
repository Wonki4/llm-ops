"""What each team of a person spent, and the person in it, for the list of their teams.

The gateway and LiteLLM may both hold them to a budget over all models. Whichever is fuller stops them first, so
that is the one shown. Without any it is what LiteLLM counted. Budgets for single models are left to the team's page.
"""

from collections.abc import Collection
from datetime import UTC, datetime
from math import inf
from time import monotonic
from typing import NamedTuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.services.budget_periods import Window
from app.services.litellm_totals import Totals, teams_of_person
from app.services.model_budgets import ALL_MODELS, Subject, dollars, in_total, raises, spent_in
from app.services.subject_limits import Found, period_of, rules_of, window_of

# What a team spent is the same for all who look, and adding up a big one takes a while. The spend itself
# arrives a minute late anyway.
KEPT_SECONDS = 30
_added_up: dict[tuple[Subject, Window], tuple[float, int]] = {}  # until when, and nano-dollars


def _now() -> datetime:
    return datetime.now(UTC)


class Held(NamedTuple):
    spent: float
    budget: float | None
    period: str | None
    window: Window | None  # None where the spend never starts again, or when is not known here

    @property
    def share(self) -> float:
        """How full it is. A budget of nothing stops everything."""
        if self.budget is None:
            return 0
        return self.spent / self.budget if self.budget else inf

    def shown(self) -> dict:
        return self._asdict() | {"window": self.window and self.window.shown()}


def _of_litellm(now: Totals, at: datetime) -> Held:
    counts = now.applied.window(at)
    return Held(now.spent or 0.0, now.applied_budget, counts.period if counts else now.applied.duration, counts)


def _first(gateway: Held | None, litellm: Held) -> Held:
    if gateway is None or litellm.budget is None:
        return gateway or litellm
    # Saved in both, each with a count of its own. The team's page shows the gateway's.
    is_same = abs(gateway.budget - litellm.budget) < 0.005 and gateway.period == litellm.period
    if is_same and litellm.share < 1:
        return gateway
    return max(gateway, litellm, key=lambda held: held.share)


async def _spent(db: AsyncSession, asked: set[tuple[Subject, Window]]) -> dict[tuple[Subject, Window], int]:
    now = monotonic()
    for of in [of for of, (until, _) in _added_up.items() if until <= now]:
        del _added_up[of]
    found = {of: _added_up[of][1] for of in asked if of in _added_up}
    for of, by_model in (await spent_in(db, asked - found.keys())).items():
        found[of] = in_total(by_model)
        if of[0].scope == "team":
            _added_up[of] = now + KEPT_SECONDS, found[of]
    return found


async def budgets_in_teams(
    db: AsyncSession, litellm_db: AsyncSession, user_id: str, hidden: Collection[str] = ()
) -> list[dict]:
    """For each of their teams but the hidden ones. However many there are, it asks as many questions."""
    teams = [team for team in await teams_of_person(litellm_db, user_id) if team.team_id not in hidden]
    if not teams:
        return []
    at = _now()
    subjects = {t.team_id: (Subject("team", t.team_id), Subject("team_user", t.team_id, user_id)) for t in teams}
    rules = await rules_of(db, Budget, [s for both in subjects.values() for s in both], ALL_MODELS)
    applied = {subject: found.get(ALL_MODELS, Found()).applied for subject, found in rules.items()}
    windows = {subject: window_of(rule, at) for subject, rule in applied.items() if period_of(rule)}
    spent = await _spent(db, set(windows.items()))
    raised = await raises(db, user_id=user_id)

    def held(subject: Subject, now: Totals) -> dict:
        gateway = None
        if of_time := windows.get(subject):
            nanos = max(applied[subject].nanos, raised.get(subject, 0))
            gateway = Held(dollars(spent[subject, of_time]), dollars(nanos), of_time.period, of_time)
        return _first(gateway, _of_litellm(now, at)).shown()

    return [
        {"team_id": t.team_id, "team": held(team, t.team), "me": held(me, t.member), "my_keys": t.keys}
        for t in teams
        for team, me in [subjects[t.team_id]]
    ]
