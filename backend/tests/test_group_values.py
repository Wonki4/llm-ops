"""What someone in several access groups gets: the largest value, each of budget, TPM and RPM for itself."""

import random

import pytest

from app.db.models.custom_model_budget import CustomModelBudget
from app.db.models.custom_model_rate_limit import CustomModelRateLimit
from app.services.group_values import by_size, largest, parts
from app.services.model_budgets import DOLLAR


def budget(dollars, period="1mo", group="", outside=False):
    nanos = None if dollars is None else round(dollars * DOLLAR)
    return CustomModelBudget(
        model="*", scope="group", team_id=group, nanos=nanos, period=period, outside_total=outside
    )


def rate(group, tpm, rpm):
    return CustomModelRateLimit(model="*", scope="group", team_id=group, user_id="", key_hash="", tpm=tpm, rpm=rpm)


@pytest.mark.parametrize(
    ("smaller", "larger"),
    [
        ((20, "1mo"), (50, "1mo")),
        ((100, "1mo"), (5, "1d")),  # $150 in 30 days
        ((5, "1d"), (200, "1mo")),
        ((35, "7d"), (6, "1d")),
        ((24, "1d"), (7, "6h")),
        ((90, "3d"), (31, "1d")),
        ((1_000_000, "1mo"), (None, "1h")),
        ((0, "1mo"), (0.01, "1mo")),
        # As much a day: the longer period.
        ((1, "1d"), (30, "1mo")),
        ((1, "1h"), (24, "1d")),
        ((11.111, "1d"), (333.33, "1mo")),
        ((0, "1d"), (0, "1mo")),
    ],
)
def test_the_larger_of_two_budgets(smaller, larger):
    for few, much in (("a", "b"), ("b", "a")):
        groups = {few: budget(*smaller, few), much: budget(*larger, much)}
        assert by_size(groups) == [much, few]
        assert largest(groups.values()) is groups[much]


def test_of_equal_budgets_the_name_decides():
    groups = {name: budget(10, "3d", name) for name in "cab"}
    assert by_size(groups) == ["a", "b", "c"]
    assert largest(groups.values()).team_id == "a"


def test_a_group_that_takes_the_model_out_of_the_total_comes_first():
    """No limit within the total and $500 beside it must not become no limit beside it."""
    groups = {"a": budget(None, group="a"), "b": budget(5, group="b", outside=True)}
    groups["c"] = budget(500, group="c", outside=True)
    assert by_size(groups) == ["c", "b", "a"]
    assert largest(groups.values()).team_id == "c"


def test_then_tpm_and_rpm_are_of_those_groups_too():
    dev, ml, ops = rate("dev", None, 900), rate("ml", 100, 60), rate("ops", 50, 70)
    of_both = largest([dev, ml, ops], {"ml", "ops", "without-a-rate"})
    assert (of_both.tpm, of_both.rpm) == (100, 70)
    assert largest([dev, ml], {"without-a-rate"}) is dev


def test_tpm_and_rpm_are_each_the_largest():
    dev, ml = rate("dev", 500, 5), rate("ml", 100, 60)
    both = largest([dev, ml])
    assert (both.tpm, both.rpm) == (500, 60)
    assert parts(both) == (dev, ml)
    assert (both.scope, both.team_id, both.user_id, both.key_hash, both.model) == ("group", "dev", "", "", "*")


def test_no_limit_is_the_largest():
    dev, ml = rate("dev", None, 5), rate("ml", 100, None)
    both = largest([dev, ml])
    assert (both.tpm, both.rpm) == (None, None)


def test_one_group_with_both_is_the_only_source():
    small, a, b = rate("0", 100, 60), rate("a", 500, 60), rate("b", 500, 60)
    assert largest([small, b, a]) is a
    assert largest([b]) is b and parts(b) == (b, b)


def test_one_more_group_never_takes_anything_away():
    dice = random.Random(1)

    def much(value):
        return float("inf") if value is None else value

    for _ in range(300):
        rates = [rate(str(i), dice.choice([None, 5, 7, 9]), dice.choice([None, 5, 7, 9])) for i in range(4)]
        for count in range(1, 4):
            before, after = largest(rates[:count]), largest(rates[: count + 1])
            assert much(after.tpm) >= much(before.tpm) and much(after.rpm) >= much(before.rpm)
