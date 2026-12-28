"""Which limits apply to a call, and how seldom the backend is asked about it."""

import asyncio
import time

import pytest
from limit_state import MONTH, budget, forget, rule

from app import limit_rules
from app.limit_rules import (
    Limit,
    Owner,
    budgets_for,
    hash_key,
    known,
    owner_changed,
    owner_of,
    part_for,
    rules_for,
)
from app.shards import part_of

KEY = hash_key("sk-hong")


async def applying(key="sk-hong", model="A"):
    return {limit.scope: (limit.subject, limit.rpm) for limit in await rules_for(key, model)}


async def background():
    """Let what runs beside the requests finish."""
    for _ in range(20):
        await asyncio.sleep(0.001)


# ─── Who a limit counts for ───────────────────────────────────

ALL = [rule("user", 100), rule("team_user", 60), rule("key", 30), rule("team", 500)]


async def test_personal_keys_and_team_keys_are_counted_apart(backend):
    backend.rules = ALL
    backend.owners = {hash_key("sk-x"): ["HONG", "team-x"], hash_key("sk-y"): ["HONG", "team-y"]}
    assert await applying("sk-hong") == {"user": ("HONG", 100), "key": (KEY, 30)}
    assert await applying("sk-x") == {
        "team_user": ("team-x:HONG", 60),
        "key": (hash_key("sk-x"), 30),
        "team": ("team-x", 500),
    }
    assert (await applying("sk-y"))["team_user"] == ("team-y:HONG", 60)


async def test_all_a_call_is_held_against_is_in_one_place(backend):
    """Redis checks it in one step, and a cluster does that only within one part."""
    backend.rules = ALL + [rule(r["scope"], 5, model="B") for r in ALL]
    backend.budgets = [budget(r["scope"], 5, model=m) for r in ALL for m in ("A", "B", "*")]
    backend.owners = {KEY: ["HONG", "team-x"], hash_key("sk-own"): ["HONG", ""], hash_key("sk-nobody"): ["", "team-x"]}
    for key, whose, kinds in (("sk-hong", "team-x", 3), ("sk-own", "HONG", 2), ("sk-nobody", "team-x", 2)):
        limits = [*await rules_for(key, "A"), *await rules_for(key, "B")]
        budgets = await budgets_for(key, ["A", "B"])
        assert (len(limits), len(budgets)) == (2 * kinds, 3 * kinds)
        assert {x.part for x in (*limits, *budgets)} == {part_of(whose)}
        assert part_for(hash_key(key), await owner_of(key)) == part_of(whose)


def test_a_key_without_anybody_has_a_part_of_its_own():
    assert part_for(KEY, None) == part_for(KEY, Owner("", "")) == part_of(KEY)


async def test_a_key_of_nobody_has_the_limits_of_its_team(backend):
    backend.rules = ALL
    backend.owners = {KEY: ["", "team-x"], hash_key("sk-lone"): ["", ""]}
    assert set(await applying()) == {"key", "team"}
    assert set(await applying("sk-lone")) == {"key"}


@pytest.mark.parametrize(
    ("owner", "default", "exception"),
    [
        (["HONG", ""], rule("user", 10), rule("user", 99, user_id="HONG")),
        (["HONG", "team-x"], rule("team_user", 10), rule("team_user", 99, team_id="team-x", user_id="HONG")),
        (["HONG", "team-x"], rule("team_user", 10), rule("team_user", 99, team_id="team-x")),
        (["HONG", "team-x"], rule("team", 10), rule("team", 99, team_id="team-x")),
        (["HONG", "team-x"], rule("key", 10), rule("key", 99, key_hash=KEY)),
    ],
)
@pytest.mark.parametrize("default_first", [True, False])
async def test_an_exception_wins_over_the_default(backend, owner, default, exception, default_first):
    backend.rules = [default, exception] if default_first else [exception, default]
    backend.owners = {KEY: owner}
    assert [rpm for _, rpm in (await applying()).values()] == [99]


async def test_a_person_wins_over_their_whole_team(backend):
    backend.rules = [
        rule("team_user", 90, team_id="team-x"),
        rule("team_user", 120, team_id="team-x", user_id="HONG"),
    ]
    backend.owners = {KEY: ["HONG", "team-x"]}
    assert await applying() == {"team_user": ("team-x:HONG", 120)}


async def test_a_group_sits_between_the_person_and_the_default(backend):
    """The example of the backend's ``test_a_group_sits_between_the_person_and_the_default``."""
    backend.rules = [
        rule("user", 10),
        rule("group", 50, team_id="developers"),
        rule("group", 60, team_id="researchers"),
        rule("user", 200, user_id="HONG"),
    ]
    backend.budgets = [
        budget("user", 10),
        budget("group", 50, team_id="developers"),
        budget("group", 60, team_id="researchers"),
        budget("user", 200, user_id="HONG"),
    ]
    backend.budget_groups = {"A": ["researchers", "developers"]}
    given = {
        "sk-0": ["KIM", "", []],
        "sk-1": ["KIM", "", ["developers"]],
        "sk-2": ["KIM", "", ["developers", "glm-5", "researchers"]],
        "sk-3": ["KIM", "", ["researchers", "developers"]],
        "sk-4": ["KIM", "", ["without-a-value", "researchers"]],
        "sk-5": ["HONG", "", ["developers"]],
    }
    backend.owners = {hash_key(key): owner for key, owner in given.items()}
    limits = [(await applying(key))["user"] for key in given]
    budgets = [[(b.subject, b.nanos, b.who) for b in await budgets_for(key, ["A"])] for key in given]
    assert budgets == [[(who, rpm, ("", who, ""))] for who, rpm in limits]
    assert [rpm for _, rpm in limits] == [10, 50, 60, 60, 60, 200]


async def test_tpm_and_rpm_are_each_the_largest_of_the_groups(backend):
    """As the backend's ``test_tpm_and_rpm_are_each_the_largest`` and ``test_no_limit_is_the_largest``."""
    backend.owners = {KEY: ["HONG", "", ["a", "b"]]}

    async def of(a, b):
        backend.rules = [rule("user", 1, 1), rule("group", *a, team_id="a"), rule("group", *b, team_id="b")]
        backend.now += 31
        return [(limit.rpm, limit.tpm) for limit in await rules_for("sk-hong", "A")]

    assert await of((5, 500), (60, 100)) == [(60, 500)]
    assert await of((60, 100), (5, 500)) == [(60, 500)]
    assert await of((5, None), (60, 100)) == [(60, None)]
    assert await of((None, 500), (60, None)) == []


async def test_the_largest_budget_is_the_one_the_backend_puts_first(backend):
    """It knows how much a day a budget of any period allows."""
    backend.budgets = [
        budget("user", 1000),
        budget("group", 100, team_id="dev"),
        budget("group", 5, team_id="ml", cycle="1d"),
        budget("group", 100, model="B", team_id="dev"),
        budget("group", 3, model="B", team_id="ml", cycle="1d"),
        budget("group", None, model="*", team_id="dev"),
        budget("group", 7, model="*", team_id="ml"),
    ]
    backend.budget_groups = {"A": ["ml", "dev"], "B": ["dev", "ml"], "*": ["dev", "ml"]}
    backend.owners = {KEY: ["HONG", "", ["dev", "ml"]]}
    found = {b.model: (b.nanos, b.window.id) for b in await budgets_for("sk-hong", ["A", "B"])}
    assert found == {"A": (5, "1d@2026-12-23T00"), "B": (100, MONTH)}


async def test_a_group_does_not_reach_a_team_of_its_name(backend):
    backend.rules, backend.budgets = [rule("group", 50, team_id="team-x")], [budget("group", 50, team_id="team-x")]
    backend.owners = {KEY: ["HONG", "team-x", ["team-x"]]}
    assert await applying() == {}
    assert await budgets_for("sk-hong", ["A"]) == []


async def test_a_backend_from_before_the_largest_counted(backend):
    """It does not say which budget is the largest, but the order an admin gave the groups. That goes on counting."""
    backend.budgets = [
        budget("user", 10),
        budget("group", 20, team_id="everyone"),
        budget("group", 50, team_id="developers"),
        budget("group", 7, "B", team_id="everyone"),
    ]
    backend.groups = ["developers", "everyone"]
    backend.owners = {KEY: ["HONG", "", ["glm-5", "everyone", "developers"]]}
    assert {b.model: b.nanos for b in await budgets_for("sk-hong", ["A", "B"])} == {"A": 50, "B": 7}


async def test_other_subjects_do_not_apply(backend):
    backend.rules = [
        rule("user", 1, user_id="KIM"),
        rule("user", 1, user_id="HONG"),
        rule("team", 1, team_id="team-y"),
        rule("key", 1, key_hash="f" * 64),
        rule("team_user", 1, team_id="team-y", user_id="HONG"),
        rule("team_user", 1, team_id="team-x", user_id="KIM"),
    ]
    backend.owners = {KEY: ["HONG", "team-x"]}
    assert await applying() == {}


async def test_an_exception_replaces_the_default_as_a_whole(backend):
    backend.rules = [rule("user", 100, 200_000), rule("user", 300, user_id="HONG")]
    assert await rules_for("sk-hong", "A") == [Limit("user", "HONG", "A", 300, None, part_of("HONG"))]
    forget()
    backend.rules = [rule("user", 100, 200_000), rule("user", user_id="HONG")]
    assert await rules_for("sk-hong", "A") == [], "an empty exception is unlimited"


async def test_a_key_litellm_does_not_know_has_no_limits(backend):
    backend.owners = {KEY: None}
    assert await applying() == {}


# ─── Which model a name means ─────────────────────────────────

PICKER = "claude-router-" + b"A".hex()


@pytest.mark.parametrize(
    ("name", "models"),
    [
        ("A", ["A"]),
        ("id-of-a", ["A"]),
        # What LiteLLM turns back into a model's name for Claude Code, which it shows models under.
        ("A[1m]", ["A"]),
        ("A[1M]", ["A"]),
        (PICKER, ["A"]),
        (PICKER + "[1m]", ["A"]),
        # The model string of a deployment reaches every model that has such a deployment.
        ("hosted_vllm/a", ["A", "B"]),
        # A model may really be called that.
        ("C[1m]", ["C[1m]"]),
        # An alias is unknown here. Rules may exist for any form of its name.
        ("alias", ["alias"]),
        ("alias[1m]", ["alias[1m]", "alias"]),
        ("claude-router-zz", ["claude-router-zz"]),
        ("x" * 5000, []),
    ],
)
async def test_the_models_a_name_may_mean(backend, name, models):
    backend.names = {
        "models": ["A", "B", "C[1m]"],
        "by_deployment_id": {"id-of-a": "A", "id-of-b": "B"},
        "by_target": {"hosted_vllm/a": ["A", "B"]},
    }
    everything = ["A", "B", "C", "C[1m]", "alias", "alias[1m]", "claude-router-zz", "x" * 5000]
    backend.rules = [rule("user", 5, model=m) for m in everything]
    assert [limit.model for limit in await rules_for("sk-hong", name)] == models


async def test_the_names_stay_when_a_restarted_backend_does_not_know_them_yet(backend):
    backend.names["by_deployment_id"] = {"id-of-a": "A"}
    backend.rules = [rule("user", 100)]
    assert [x.rpm for x in await rules_for("sk-hong", "id-of-a")] == [100]
    backend.names, backend.rules = None, [rule("user", 50)]
    backend.now += 31
    assert [x.rpm for x in await rules_for("sk-hong", "id-of-a")] == [50]


async def test_a_new_gateway_starts_without_the_names(backend):
    backend.names, backend.rules = None, [rule("user", 100)]
    assert [x.rpm for x in await rules_for("sk-hong", "A")] == [100]


async def test_rules_for_someone_else_do_not_hide_those_of_the_other_model(backend):
    backend.names["by_target"] = {"vllm/a": ["A", "B"]}
    backend.rules = [rule("user", 5, model="A", user_id="SOMEONE"), rule("user", 100, model="B")]
    assert [(x.model, x.rpm) for x in await rules_for("sk-hong", "vllm/a")] == [("B", 100)]


# ─── How often the backend is asked ───────────────────────────


async def test_thousands_of_users_cost_a_handful_of_questions(backend):
    backend.rules = [rule("user", 100, model=m) for m in ("A", "B")]
    keys = [f"sk-{i}" for i in range(5000)]
    found = await asyncio.gather(*(rules_for(key, m) for key in keys for m in ("A", "B")))
    assert all(len(limits) == 1 for limits in found)
    assert backend.asked_rules == 1
    assert len(backend.asked_owners) <= 11
    assert sum(len(asked) for asked in backend.asked_owners) == 5000, "nobody is asked about twice"
    asked = backend.asked
    backend.now += 15
    await asyncio.gather(*(rules_for(key, "A") for key in keys))
    assert backend.asked == asked


async def test_the_key_itself_stays_here(backend):
    await rules_for("sk-hong", "A")
    assert backend.asked_owners == [[KEY]]


async def test_a_call_counts_once_for_all_models_together(backend):
    """Also when nobody knows the model, when the name may mean two, and when somebody asks for "*" itself."""
    backend.rules = [rule("user", 5), rule("user", 6, model="B"), rule("user", 9, 900, model="*")]
    backend.names = {"models": ["A", "B"], "by_deployment_id": {}, "by_target": {"hosted_vllm/a": ["A", "B"]}}

    async def models(name):
        return [(limit.model, limit.rpm, limit.tpm) for limit in await rules_for("sk-hong", name)]

    total = ("*", 9, 900)
    assert await models("A") == [("A", 5, None), total]
    assert await models("hosted_vllm/a") == [("A", 5, None), ("B", 6, None), total]
    for name in ("unknown", "*", "x" * 5000):
        assert await models(name) == [total]


async def test_all_models_together_have_limits_for_each_subject(backend):
    backend.rules = [rule(r["scope"], r["rpm"], model="*") for r in ALL]
    backend.owners = {KEY: ["HONG", "team-x"]}
    assert await applying("sk-1") == {"user": ("HONG", 100), "key": (hash_key("sk-1"), 30)}
    assert await applying() == {"team_user": ("team-x:HONG", 60), "key": (KEY, 30), "team": ("team-x", 500)}


async def test_a_model_without_rules_costs_nothing(backend):
    assert await rules_for("sk-hong", "B") == []
    assert backend.asked_owners == []


async def test_a_changed_rule_arrives_within_30_seconds(backend):
    await rules_for("sk-hong", "A")
    backend.rules = [rule("user", 7)]
    backend.now += 19
    assert await applying() == {"user": ("HONG", 100)}
    assert backend.asked_rules == 1
    backend.now += 11
    assert await applying() == {"user": ("HONG", 7)}


async def test_busy_gateways_read_the_rules_beside_the_requests(backend):
    await rules_for("sk-hong", "A")
    backend.rules = [rule("user", 7)]
    backend.now += 21
    assert await applying() == {"user": ("HONG", 100)}, "nobody waits for the new rules yet"
    await background()
    assert await applying() == {"user": ("HONG", 7)}
    assert backend.asked_rules == 2


@pytest.mark.parametrize("later", [2, 3600])
@pytest.mark.parametrize(("team", "scope", "seconds"), [("team-x", "team", 600), ("", "user", 60)])
async def test_the_owner_of_a_key_is_checked_again_without_waiting(backend, team, scope, seconds, later):
    """A person's groups change more often than a key changes hands."""
    backend.rules = [rule(scope, 100)]
    backend.owners = {KEY: ["HONG", team]}
    before = await applying()
    backend.owners = {KEY: ["KIM", team and "team-y"]}
    backend.now += seconds - 1
    await rules_for("sk-hong", "A")
    await background()
    assert len(backend.asked_owners) == 1
    backend.now += later
    assert await applying() == before == {scope: (team or "HONG", 100)}
    await background()
    assert await applying() == {scope: ("team-y" if team else "KIM", 100)}
    assert len(backend.asked_owners) == 2


async def test_who_would_be_refused_waits_for_the_check_under_way(backend):
    """Put into a group an hour ago, their first call would still be refused with the old value."""
    before = await owner_of("sk-hong")
    assert not await owner_changed("sk-hong", before)
    assert len(backend.asked_owners) == 1, "nothing is asked for this alone"
    backend.owners = {KEY: ["HONG", "", ["dev"]]}
    backend.now += 3600
    assert await owner_of("sk-hong") == before
    assert await owner_changed("sk-hong", before)
    assert await owner_of("sk-hong") == Owner("HONG", "", ("dev",))
    assert len(backend.asked_owners) == 2


@pytest.mark.parametrize("trouble", ["takes", "status"])
async def test_who_would_be_refused_does_not_wait_long_for_the_backend(backend, monkeypatch, trouble):
    monkeypatch.setattr(limit_rules, "PATIENCE", 0.05)
    before = await owner_of("sk-hong")
    backend.now += 61
    setattr(backend, trouble, {"takes": 0.3, "status": 503}[trouble])
    assert await owner_of("sk-hong") == before
    began = time.perf_counter()
    assert not await owner_changed("sk-hong", before)
    assert time.perf_counter() - began < 0.2
    assert await owner_of("sk-hong") == before


async def test_owners_are_not_remembered_without_end(backend, monkeypatch):
    monkeypatch.setattr(limit_rules, "_MAX_OWNERS", 10)
    found = await asyncio.gather(*(rules_for(f"sk-{i}", "A") for i in range(50)))
    assert all(found)
    assert len(limit_rules._owners) == 10


# ─── A backend in trouble ─────────────────────────────────────


@pytest.mark.parametrize("trouble", ["hangs", "status"])
async def test_known_rules_hold_for_ten_minutes(backend, caplog, trouble):
    await rules_for("sk-hong", "A")
    setattr(backend, trouble, {"hangs": True, "status": 503}[trouble])
    backend.now += 590
    assert await applying() == {"user": ("HONG", 100)}
    assert "rate-limits" in caplog.text
    asked = backend.asked
    assert await applying() == {"user": ("HONG", 100)}
    assert backend.asked == asked, "a failing backend is not asked again for every request"
    backend.now += 30
    assert await applying() == {}
    setattr(backend, trouble, {"hangs": False, "status": 200}[trouble])
    await background()
    backend.now += 6
    await rules_for("sk-hong", "A")
    await background()
    assert await applying() == {"user": ("HONG", 100)}


async def test_only_the_first_requests_wait_for_a_backend_that_hangs(backend):
    await rules_for("sk-hong", "A")
    backend.hangs = True
    assert await applying("sk-new") == {}
    asked = backend.asked
    assert await applying("sk-newer") == {}
    assert backend.asked == asked
    # Later one asks again, and gets its answer without waiting for the backend's.
    backend.now += 6
    asking = asyncio.create_task(rules_for("sk-newer", "A"))
    await asyncio.sleep(0)
    assert asking.done() and asking.result() == []
    await background()
    assert backend.asked == asked + 1
    backend.hangs = False
    backend.now += 6
    await rules_for("sk-newer", "A")
    await background()
    assert await applying("sk-newer") == {"user": ("HONG", 100)}


async def test_an_answer_that_makes_no_sense_lets_requests_through(backend):
    backend.rules = [{"model": "A"}]
    assert await applying() == {}


# ─── Budgets, prices and periods ──────────────────────────────

SCOPES = ("user", "team_user", "key", "team")


async def test_a_model_and_all_models_have_budgets_for_each_subject(backend):
    key_hash = hash_key("sk-team")
    backend.owners[key_hash] = ["HONG", "team-x"]
    backend.budgets = [budget(s, 5, model=m) for s in SCOPES for m in ("A", "*")]
    found = await budgets_for("sk-team", ["A"])
    assert {(b.scope, b.model) for b in found} == {(s, m) for s in ("team_user", "key", "team") for m in ("A", "*")}
    assert {b.scope: (b.subject, b.who) for b in found} == {
        "team_user": ("team-x:HONG", ("team-x", "HONG", "")),
        "key": (key_hash, ("", "", key_hash)),
        "team": ("team-x", ("team-x", "", "")),
    }


async def test_a_personal_key_has_the_budget_of_its_user(backend):
    backend.budgets = [budget(s, 5) for s in SCOPES] + [budget("user", 9, user_id="HONG")]
    found = await budgets_for("sk-1", ["A"])
    assert [(b.scope, b.subject, b.nanos) for b in found] == [("user", "HONG", 9), ("key", hash_key("sk-1"), 5)]


async def test_an_empty_exception_lifts_a_budget_and_zero_does_not(backend):
    backend.budgets = [budget("user", 5), budget("user", None, user_id="HONG"), budget("key", 0)]
    assert [(b.scope, b.nanos) for b in await budgets_for("sk-1", ["A"])] == [("key", 0)]


async def test_naming_two_models_checks_the_total_once(backend):
    backend.budgets = [budget("user", 5, model=m) for m in ("A", "B", "*", "C")]
    found = await budgets_for("sk-1", ["A", "B", "A"])
    assert [b.model for b in found] == ["A", "B", "*"]


async def test_the_total_holds_for_models_nobody_knows_too(backend):
    backend.budgets = [budget("user", 5, model="*")]
    assert [b.model for b in await budgets_for("sk-1", ["no-such-model"])] == ["*"]
    assert [b.model for b in await budgets_for("sk-1", ["x" * 100_000])] == ["*"]


async def test_a_limit_exception_leaves_the_budget_alone(backend):
    backend.rules = [rule("user", rpm=10), rule("user", user_id="HONG")]
    backend.budgets = [budget("user", 5)]
    assert await rules_for("sk-1", "A") == []
    assert [b.nanos for b in await budgets_for("sk-1", ["A"])] == [5]


async def test_without_budgets_nobody_waits_for_an_owner(backend):
    assert await budgets_for("sk-1", ["A"]) == []
    assert backend.asked_owners == []


async def test_the_owner_of_a_key(backend):
    backend.owners = {hash_key("sk-team"): ["HONG", "team-x"], hash_key("sk-gone"): None}
    assert await owner_of("sk-team") == Owner("HONG", "team-x")
    assert await owner_of("sk-gone") is None


async def test_a_cost_counts_for_the_budgets_of_whoever_has_the_key(backend):
    backend.budgets = [budget(s, 5) for s in SCOPES] + [budget("team", 5, model="B"), budget("user", 5, model="*")]
    await rules_for("sk-1", "A")

    def subjects(owner):
        return [(b.scope, b.subject, b.model) for b in known().budgets_of("hash", owner, ["A", "*"], 0)]

    assert subjects(Owner("HONG", "")) == [("user", "HONG", "A"), ("key", "hash", "A"), ("user", "HONG", "*")]
    of_team = [("team_user", "team-x:HONG", "A"), ("key", "hash", "A"), ("team", "team-x", "A")]
    assert subjects(Owner("HONG", "team-x")) == of_team
    assert subjects(None) == [("key", "hash", "A")]


async def test_every_budget_has_the_window_of_its_own_period(backend):
    backend.budgets = [budget("user", 5, cycle="1d"), budget("user", 9, model="*"), budget("key", 7, cycle="6h")]
    found = await budgets_for("sk-1", ["A"])
    assert {(b.scope, b.model): (b.window.id, b.window.starts_again) for b in found} == {
        ("user", "A"): ("1d@2026-12-23T00", "2026-12-24"),
        ("key", "A"): ("6h@2026-12-23T12", "2026-12-23T18:00:00+09:00"),
        ("user", "*"): (MONTH, "2027-01-01"),
    }


async def test_an_exception_can_have_another_period_than_the_default(backend):
    backend.budgets = [budget("user", 50), budget("user", 5, user_id="HONG", cycle="1d")]
    backend.owners = {hash_key("sk-kim"): ["KIM", ""]}
    [hong], [kim] = await budgets_for("sk-1", ["A"]), await budgets_for("sk-kim", ["A"])
    assert (hong.nanos, hong.window.id) == (5, "1d@2026-12-23T00")
    assert (kim.nanos, kim.window.id) == (50, MONTH)


async def test_prices_and_periods_outlive_the_rules(backend):
    backend.rules = [rule("user", rpm=10)]
    backend.budgets = [budget("user", 5)]
    backend.prices = {"a1": [1e-6, 2e-6, 0, 0]}
    await rules_for("sk-1", "A")
    backend.status = 503
    backend.now += 601
    assert await rules_for("sk-1", "A") == [] and await budgets_for("sk-1", ["A"]) == []
    assert known().prices == {"a1": (1e-6, 2e-6, 0, 0)}
    assert known().window("1mo", 0).id == MONTH
    assert known().meant_by("A") == ["A"]


async def test_prices_stay_when_the_backend_does_not_know_them(backend):
    backend.prices = {"a1": [1e-6, 0, 0, 0]}
    await rules_for("sk-1", "A")
    backend.prices = None
    backend.budgets = [budget("user", 7)]
    backend.now += 31
    assert [b.nanos for b in await budgets_for("sk-1", ["A"])] == [7]
    assert known().prices == {"a1": (1e-6, 0, 0, 0)}


async def test_an_older_backend_sends_only_rules(backend):
    backend.rules, backend.windows = [rule("user", rpm=10)], None
    assert [limit.rpm for limit in await rules_for("sk-1", "A")] == [10]
    assert await budgets_for("sk-1", ["A"]) == []
    assert (known().prices, known().takes_costs) == ({}, False)


async def test_a_period_starts_again_without_the_backend(backend):
    assert known() is None
    december = ["december", 0, 1798729200, "2027-01-01"]
    backend.windows = {"1mo": [december, ["january", 1798729200, 1801407600, "2027-02-01"]]}
    backend.budgets = [budget("user", 5)]
    await rules_for("sk-1", "A")
    windows = [known().window("1mo", now) for now in (1798729199, 1798729200, 1801407599, 1801407600)]
    assert [w and w.id for w in windows] == ["december", "january", "january", None]
    assert known().window("7d", 0) is None
    assert known().budgets_of("hash", Owner("HONG", ""), ["A"], 1801407600) == [], "nobody knows when it started"


async def test_nobody_waits_long_for_the_owner_of_a_key(backend, monkeypatch):
    monkeypatch.setattr(limit_rules, "PATIENCE", 0.05)
    await rules_for("sk-known", "A")
    backend.takes = 0.2
    began = time.perf_counter()
    assert await rules_for("sk-new", "A") == []
    assert time.perf_counter() - began < 0.15
    await asyncio.sleep(0.3)
    assert [limit.rpm for limit in await rules_for("sk-new", "A")] == [100], "the answer was not lost"
