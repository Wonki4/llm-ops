"""Which limits apply to a call, and how seldom the backend is asked about it."""

import asyncio

import httpx
import pytest
from limit_state import PlayedBackend, forget, rule

from app import limit_rules
from app.config import settings
from app.limit_rules import Limit, hash_key, rules_for

_RealAsyncClient = httpx.AsyncClient
KEY = hash_key("sk-hong")


@pytest.fixture
def backend(monkeypatch):
    played = PlayedBackend(rule("user", 100))
    played.now = 1000.0
    monkeypatch.setattr(settings, "backend_base_url", "http://backend:8000")
    monkeypatch.setattr(settings, "backend_api_key", "shared")

    async def handler(request):
        await asyncio.sleep(0)
        return played.answer(request)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        limit_rules.httpx, "AsyncClient", lambda **kw: _RealAsyncClient(**kw | {"transport": transport})
    )
    monkeypatch.setattr(limit_rules, "monotonic", lambda: played.now)
    monkeypatch.setattr(limit_rules, "_GATHER_AGING", 0)
    forget()
    yield played
    forget()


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
    assert await rules_for("sk-hong", "A") == [Limit("user", "HONG", "A", 300, None)]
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


async def test_the_owner_of_a_key_is_checked_again_without_waiting(backend):
    await rules_for("sk-hong", "A")
    backend.owners = {KEY: ["KIM", ""]}
    backend.now += 599
    await rules_for("sk-hong", "A")
    await background()
    assert len(backend.asked_owners) == 1
    backend.now += 2
    assert await applying() == {"user": ("HONG", 100)}
    await background()
    assert await applying() == {"user": ("KIM", 100)}
    assert len(backend.asked_owners) == 2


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
    assert "rate limits" in caplog.text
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
