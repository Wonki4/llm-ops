"""Which per-model rate limit applies to a call."""

from unittest.mock import AsyncMock

import pytest

from app.db.models.custom_model_rate_limit import CustomModelRateLimit
from app.services import model_rate_limits as service
from app.services.model_rate_limits import Caller, pick, served_models, subject_error

KEY = "a" * 64
HONG = Caller(user_id="HONG", team_id="team-x", key_hash=KEY)
PERSONAL = Caller(user_id="HONG", team_id="", key_hash=KEY)


def rule(scope, rpm=None, tpm=None, **subject):
    fields = {"team_id": "", "user_id": "", "key_hash": ""} | subject
    return CustomModelRateLimit(model="A", scope=scope, rpm=rpm, tpm=tpm, **fields)


def rpms(rules, caller):
    return {scope: r.rpm for scope, r in pick(rules, caller).items()}


def test_defaults_apply_to_everyone():
    rules = [rule("user", 100), rule("team_user", 60), rule("key", 30), rule("team", 500)]
    assert rpms(rules, HONG) == {"team_user": 60, "key": 30, "team": 500}
    assert rpms(rules, PERSONAL) == {"user": 100, "key": 30}


def test_a_personal_limit_never_applies_to_a_team_key():
    rules = [rule("user", 100), rule("user", 7, user_id="HONG")]
    assert rpms(rules, PERSONAL) == {"user": 7}
    assert pick(rules, HONG) == {}


@pytest.mark.parametrize(
    ("scope", "subject"),
    [
        ("user", {"user_id": "HONG"}),
        ("team_user", {"team_id": "team-x", "user_id": "HONG"}),
        ("key", {"key_hash": KEY}),
        ("team", {"team_id": "team-x"}),
    ],
)
@pytest.mark.parametrize("default_first", [True, False])
def test_an_exception_wins_over_the_default(scope, subject, default_first):
    rules = [rule(scope, 10), rule(scope, 99, **subject)]
    caller = PERSONAL if scope == "user" else HONG
    assert rpms(rules if default_first else rules[::-1], caller) == {scope: 99}


def test_a_team_wide_member_limit_sits_between_the_default_and_the_person():
    default, team, person = (
        rule("team_user", 60),
        rule("team_user", 90, team_id="team-x"),
        rule("team_user", 120, team_id="team-x", user_id="HONG"),
    )
    assert rpms([default, person, team], HONG) == {"team_user": 120}
    assert rpms([default, team], HONG) == {"team_user": 90}
    assert rpms([default, team], Caller("HONG", "team-y", KEY)) == {"team_user": 60}


def test_other_subjects_do_not_apply():
    rules = [
        rule("user", 1, user_id="KIM"),
        rule("team", 1, team_id="team-y"),
        rule("key", 1, key_hash="f" * 64),
        rule("team_user", 1, team_id="team-y", user_id="HONG"),
        rule("team_user", 1, team_id="team-x", user_id="KIM"),
    ]
    assert pick(rules, HONG) == {}
    assert pick(rules, PERSONAL) == {}


def test_an_exception_replaces_the_default_as_a_whole():
    picked = pick([rule("user", 100, 200_000), rule("user", 300, None, user_id="HONG")], PERSONAL)["user"]
    assert (picked.rpm, picked.tpm) == (300, None)


def test_a_call_without_a_team_or_a_user_skips_those_limits():
    rules = [rule("user", 100), rule("team_user", 60), rule("key", 30), rule("team", 500)]
    assert set(rpms(rules, PERSONAL)) == {"user", "key"}
    assert set(rpms(rules, Caller("", "team-x", KEY))) == {"key", "team"}


@pytest.mark.parametrize(
    ("scope", "subject", "ok"),
    [
        ("user", ("", "", ""), True),
        ("user", ("", "HONG", ""), True),
        ("user", ("team-x", "HONG", ""), False),
        ("team_user", ("", "", ""), True),
        ("team_user", ("team-x", "", ""), True),
        ("team_user", ("team-x", "HONG", ""), True),
        ("team_user", ("", "HONG", ""), False),
        ("key", ("", "", KEY), True),
        ("key", ("", "", "sk-a-raw-key"), False),
        ("key", ("team-x", "", ""), False),
        ("team", ("team-x", "", ""), True),
        ("team", ("team-x", "HONG", ""), False),
    ],
)
def test_a_subject_has_to_fit_its_scope(scope, subject, ok):
    assert (subject_error(scope, *subject) is None) is ok


async def test_the_names_of_models_are_kept_and_a_failed_read_is_repeated_soon(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(service, "monotonic", lambda: now[0])
    monkeypatch.setattr(service, "_served", None)
    monkeypatch.setattr(service, "_read_again_at", float("-inf"))
    rows = [
        {"model_name": "B", "model_info": {"id": "id-of-b"}, "litellm_params": {"model": "hosted_vllm/a"}},
        {"model_name": "A", "model_info": {"id": "id-of-a"}, "litellm_params": {"model": "hosted_vllm/a"}},
        {"model_name": "A", "model_info": None},
    ]
    names = service.Names(["A", "B"], {"id-of-a": "A", "id-of-b": "B"}, {"hosted_vllm/a": ["A", "B"]})
    known = service.Served(names, rows)
    litellm = AsyncMock(get_model_info=AsyncMock(side_effect=RuntimeError("down")))
    assert await served_models(litellm) is None
    await served_models(litellm)
    assert litellm.get_model_info.await_count == 1
    now[0] += 6
    litellm.get_model_info = AsyncMock(return_value=rows)
    assert await served_models(litellm) == known
    now[0] += 19
    litellm.get_model_info = AsyncMock(side_effect=RuntimeError("down"))
    assert await served_models(litellm) == known
    now[0] += 2
    assert await served_models(litellm) == known, "the last known names stay in use"
    litellm.get_model_info.assert_awaited_once()
