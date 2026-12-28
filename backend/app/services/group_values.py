"""What someone in several access groups gets: the largest value, each of budget, TPM and RPM for itself.

So nobody gets less by coming into one more group. A group that takes the model out of the total of all models
comes before those that do not. Then the values are of such groups only: mixed, they would be a value that no
group gives. The gateway is told the order of the budgets, and does the same for TPM and RPM (``Rules.rate`` in
its ``limit_rules.py``).
"""

from collections.abc import Collection, Iterable, Mapping
from fractions import Fraction
from typing import Any, NamedTuple, Protocol

from app.db.models.custom_model_budget import CustomModelBudget as Budget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit as RateLimit
from app.services.budget_periods import hours_in


class Amount(Protocol):
    """A budget, whoever it is for."""

    nanos: int | None
    period: str
    outside_total: bool


def by_size(budgets: Mapping[str, Amount]) -> list[str]:
    """The groups with a budget for one model, in the order they count. The first is the one that applies.

    Those that take it out of the total come first, and of these or the others the largest. Budgets of other
    periods are compared by what they allow a day, and no limit is the largest. Of equal ones the longer period
    comes first and then the name, so that the gateways and all screens mean the same group.
    """

    def size(group: str) -> tuple[bool, bool, Fraction, int]:
        nanos, hours = budgets[group].nanos, hours_in(budgets[group].period)
        return bool(budgets[group].outside_total), nanos is None, Fraction(nanos or 0, hours), hours

    return sorted(sorted(budgets), key=size, reverse=True)


class LargestRate(NamedTuple):
    """TPM and RPM that come from two groups. For the rest it is the rule its TPM is from."""

    of_tpm: RateLimit
    of_rpm: RateLimit

    @property
    def tpm(self) -> int | None:
        return self.of_tpm.tpm

    @property
    def rpm(self) -> int | None:
        return self.of_rpm.rpm

    def __getattr__(self, name: str) -> Any:
        return getattr(self.of_tpm, name)


def parts(rate: RateLimit | LargestRate) -> tuple[RateLimit, RateLimit]:
    """The rule its TPM is from, and the one its RPM is from."""
    return rate if isinstance(rate, LargestRate) else (rate, rate)


def _largest_rate(rates: Iterable[RateLimit]) -> RateLimit | LargestRate:
    def much(value: int | None) -> float:
        return float("inf") if value is None else value

    rates = sorted(rates, key=lambda rate: rate.team_id)
    of_tpm = max(rates, key=lambda rate: (much(rate.tpm), much(rate.rpm)))
    of_rpm = max(rates, key=lambda rate: (much(rate.rpm), much(rate.tpm)))
    return of_tpm if much(of_tpm.rpm) == much(of_rpm.rpm) else LargestRate(of_tpm, of_rpm)


def largest(rules: Iterable[Budget] | Iterable[RateLimit], outside: Collection[str] = ()) -> Any:
    """The value of someone in the groups these rules are of. They are for one model, and of one kind.

    ``outside`` are the groups whose budget takes the model out of the total. A budget says so itself.
    """
    rules = list(rules)
    if isinstance(rules[0], RateLimit):
        return _largest_rate([rule for rule in rules if rule.team_id in outside] or rules)
    of_group = {rule.team_id: rule for rule in rules}
    return of_group[by_size(of_group)[0]]
