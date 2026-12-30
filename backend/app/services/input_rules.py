"""Which model answers a call to another one, by what its input is: what a rule may say, and who reads it."""

import asyncio
from collections import defaultdict
from collections.abc import Callable

import httpx
from sqlalchemy import or_, select
from sqlalchemy import text as text_of
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.models.custom_input_rule import CustomInputRule as Rule
from app.services.model_registry import safe_api_base
from app.services.personal_access import access_groups_from_model_info, people_with, teams_with

MOST_STEPS = 5

# LiteLLM's names for the servers that run a model themselves, as vLLM and SGLang do.
_SERVERS = ("hosted_vllm", "openai")
_COUNT_TIMEOUT = 3


def models_of(rows: list[dict]) -> list[str]:
    """LiteLLM's models that can be called by their name. ``org/*`` stands for others."""
    return sorted({row["model_name"] for row in rows if "*" not in row["model_name"]})


def most_input(rows: list[dict]) -> dict[str, int]:
    """How many tokens of input each model takes, where LiteLLM knows it. A name may have several entries."""
    found = {}
    for row in rows:
        name = row["model_name"]
        try:
            most = int((row.get("model_info") or {}).get("max_input_tokens") or 0)
        except (TypeError, ValueError):
            continue
        if most > 0 and "*" not in name:
            found[name] = min(most, found.get(name, most))
    return found


def _wrong_steps(steps: list[dict]) -> str | None:
    if not 1 <= len(steps) <= MOST_STEPS:
        return f"Each list takes 1 to {MOST_STEPS} rows"
    limits = [step["up_to"] for step in steps]
    if limits[-1] is not None or None in limits[:-1]:
        return "The last row of a list has no limit, and every other has one"
    if any(b <= a for a, b in zip(limits, limits[1:-1], strict=False)):
        return "Each row needs a higher limit than the one before it"
    names = [step["model"] for step in steps]
    for a, b in zip(names, names[1:], strict=False):
        if a == b:
            return f"Two rows in a row call {a}. Leave one of them out"
    return None


def what_is_wrong(model: str, text: list[dict], media: list[dict] | None, known: list[str]) -> str | None:
    """Why this cannot be the rule of ``model``, for the super admin who wrote it."""
    for steps in (text, media):
        if steps is not None and (wrong := _wrong_steps(steps)):
            return wrong
    called = dict.fromkeys(step["model"] for step in [*text, *(media or [])])
    for name in (model, *called):
        if name not in known:
            return f"LiteLLM has no model named {name}"
    if len(called) < 2:
        return "A rule needs at least two different models"
    return None


async def rule_of(db: AsyncSession, model: str) -> Rule | None:
    found = select(Rule).where(Rule.model == model).execution_options(populate_existing=True)
    return (await db.execute(found)).scalar_one_or_none()


async def models_with_a_rule(db: AsyncSession) -> list[str]:
    return list(await db.scalars(select(Rule.model).order_by(Rule.model)))


async def rules_that_call(db: AsyncSession, model: str) -> list[str]:
    """The other models whose rule names this one."""
    step = [{"model": model}]
    named = or_(Rule.text_steps.contains(step), Rule.media_steps.contains(step))
    return list(await db.scalars(select(Rule.model).where(named, Rule.model != model).order_by(Rule.model)))


def where_to_count(model: str, served: list[dict]) -> list[list[str]]:
    """The addresses that say how many tokens an input of ``model`` has, each with the server's name for the model.

    A server that wants a key does not answer: LiteLLM keeps that one for itself.
    """
    places = {}
    for row in served:
        params = row.get("litellm_params") or {}
        target = str(params.get("model") or "")
        provider = params.get("custom_llm_provider") or target.partition("/")[0]
        name = target.removeprefix(f"{provider}/")
        base = safe_api_base(params.get("api_base")) or ""
        if row["model_name"] == model and provider in _SERVERS and base.startswith(("http://", "https://")):
            places[f"{base.rstrip('/')}/messages/count_tokens", name] = None
    return [list(place) for place in places]


async def some_server_counts(places: list[list[str]]) -> bool:
    """Asks each of them once, for a text of one word."""

    async def counts(client: httpx.AsyncClient, url: str, name: str) -> bool:
        asked = {"model": name, "messages": [{"role": "user", "content": "hi"}]}
        try:
            async with asyncio.timeout(_COUNT_TIMEOUT):
                answer = await client.post(url, json=asked)
            return answer.status_code == 200 and type(answer.json()["input_tokens"]) is int
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError, KeyError, TypeError):
            return False

    async with httpx.AsyncClient(verify=settings.ssl_verify) as client:
        return any(await asyncio.gather(*(counts(client, *place) for place in places)))


async def cautions(
    litellm_db: AsyncSession,
    model: str,
    text: list[dict],
    media: list[dict] | None,
    served: list[dict],
    count_on_server: bool = False,
) -> list[dict]:
    """What a super admin should know about a rule that is right in itself. LiteLLM checks each call against the
    model that is really called, so a rule can cost somebody what worked before.
    """
    infos = defaultdict(list)  # a name may have several entries
    for row in served:
        infos[row["model_name"]].append(row.get("model_info") or {})

    def known(name: str, field: str) -> list:
        return [info[field] for info in infos[name] if info.get(field) is not None]

    def can(name: str, field: str) -> bool:
        return all(info.get(field) for info in infos[name])

    if model not in infos:
        return [{"kind": "unused", "model": model}]
    steps = [*text, *(media or [])]
    called = list(dict.fromkeys(step["model"] for step in steps))
    found = [{"kind": "gone", "model": name} for name in called if name not in infos]
    if count_on_server and not where_to_count(model, served):
        found.append({"kind": "not_counted", "model": model})
    others = [name for name in called if name in infos and name != model]

    groups = access_groups_from_model_info(served)
    for kind, table, may_use in (("teams", "Team", teams_with), ("people", "User", people_with)):
        counts = await _without(litellm_db, table, may_use, model, others, groups)
        found += [{"kind": kind, "model": name, "count": n} for name, n in zip(others, counts, strict=True) if n]
    for name in others:
        if missing := sorted(group for group, names in groups.items() if model in names and name not in names):
            found.append({"kind": "groups", "model": name, "groups": missing})

    takes = most_input(served)
    for step in steps:
        most = takes.get(step["model"])
        if step["up_to"] and most and step["up_to"] > most:
            found.append({"kind": "over_limit", "model": step["model"], "up_to": step["up_to"], "max_input": most})
    for *_, before, last in (rows for rows in (text, media or []) if len(rows) > 1):
        most = takes.get(last["model"])
        if most and most <= before["up_to"]:
            found.append({"kind": "too_small", "model": last["model"], "above": before["up_to"], "max_input": most})

    if media:
        for name in dict.fromkeys(step["model"] for step in media):
            if name in infos and not can(name, "supports_vision"):
                found.append({"kind": "not_for_images", "model": name})
    for name in others:
        if not media and can(model, "supports_vision") and not can(name, "supports_vision"):
            found.append({"kind": "images_lost", "model": name})
        ours, theirs = known(model, "mode")[:1], known(name, "mode")[:1]
        if ours and theirs and ours != theirs:
            found.append({"kind": "mode", "model": name, "mode": theirs[0], "called_mode": ours[0]})
        if can(model, "supports_function_calling") and not can(name, "supports_function_calling"):
            found.append({"kind": "no_tools", "model": name})
    return [caution for i, caution in enumerate(found) if caution not in found[:i]]


def in_effect(model: str, text: list[dict], media: list[dict] | None, served: set[str]) -> dict | None:
    """The rule as the gateway follows it, past models that are gone from LiteLLM. None: ``model`` answers all."""
    if model not in served:
        return None

    def left(steps: list[dict]) -> list[dict]:
        kept = [step for step in steps if step["model"] in served]
        if not kept or kept[-1]["up_to"]:
            kept.append({"up_to": None, "model": model})  # no row takes these, so the called one does
        return [a for a, b in zip(kept, [*kept[1:], None], strict=True) if not b or a["model"] != b["model"]]

    rule = {"text": left(text), "media": media and left(media)}
    names = {step["model"] for step in [*rule["text"], *(rule["media"] or [])]}
    return None if names == {model} else rule


async def _without(
    litellm_db: AsyncSession, table: str, with_: Callable, model: str, others: list[str], groups: dict[str, list[str]]
) -> list[int]:
    """How many teams or people may use ``model`` and not the other one, for each of them. Reads the table once."""
    if not others:
        return []
    (may_use, params), *conditions = (with_(name, groups, n) for n, name in enumerate([model, *others]))
    counts = ", ".join(f"COUNT(*) FILTER (WHERE NOT {condition})" for condition, _ in conditions)
    for _, more in conditions:
        params |= more
    row = await litellm_db.execute(text_of(f'SELECT {counts} FROM "LiteLLM_{table}Table" t WHERE {may_use}'), params)
    return list(row.one())


async def rules_for_gateway(db: AsyncSession, served: list[dict] | None) -> dict[str, dict]:
    """``count_at`` is only there for a rule that counts on a server. Without an address the gateway guesses.

    ``served`` is None as long as LiteLLM never answered, and so is ``count_at``. The gateway then keeps what it has.
    """

    def short(steps: list[dict] | None) -> list | None:
        return steps and [[step["up_to"], step["model"]] for step in steps]

    rows = await db.execute(select(Rule.model, Rule.text_steps, Rule.media_steps, Rule.count_on_server))
    return {
        model: {"text": short(text), "media": short(media)}
        | ({"count_at": None if served is None else where_to_count(model, served)} if count_on_server else {})
        for model, text, media, count_on_server in rows
    }
