"""Which model answers a call to another one, by what its input is: what a rule may say, and who reads it."""

from collections import defaultdict

from sqlalchemy import or_, select
from sqlalchemy import text as text_of
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.custom_input_rule import CustomInputRule as Rule
from app.services.personal_access import access_groups_from_model_info, teams_with

MOST_STEPS = 5


def models_of(rows: list[dict]) -> list[str]:
    """LiteLLM's models that can be called by their name. ``org/*`` stands for others."""
    return sorted({row["model_name"] for row in rows if "*" not in row["model_name"]})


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
    return (await db.execute(select(Rule).where(Rule.model == model))).scalar_one_or_none()


async def rules_that_call(db: AsyncSession, model: str) -> list[str]:
    """The other models whose rule names this one."""
    step = [{"model": model}]
    named = or_(Rule.text_steps.contains(step), Rule.media_steps.contains(step))
    return list(await db.scalars(select(Rule.model).where(named, Rule.model != model).order_by(Rule.model)))


async def cautions(
    litellm_db: AsyncSession, model: str, text: list[dict], media: list[dict] | None, served: list[dict]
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
    others = [name for name in called if name in infos and name != model]

    groups = access_groups_from_model_info(served)
    for name, count in zip(others, await _teams_without(litellm_db, model, others, groups), strict=True):
        if count:
            found.append({"kind": "teams", "model": name, "count": count})
    for name in others:
        if missing := sorted(group for group, names in groups.items() if model in names and name not in names):
            found.append({"kind": "groups", "model": name, "groups": missing})

    for step in steps:
        most = min(known(step["model"], "max_input_tokens"), default=None)
        if step["up_to"] and most and step["up_to"] > most:
            found.append({"kind": "over_limit", "model": step["model"], "up_to": step["up_to"], "max_input": most})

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
    return found


async def _teams_without(
    litellm_db: AsyncSession, model: str, others: list[str], groups: dict[str, list[str]]
) -> list[int]:
    """How many teams may use ``model`` and not the other one, for each of them. Reads the teams once."""
    if not others:
        return []
    (may_use, params), *conditions = (teams_with(name, groups, n) for n, name in enumerate([model, *others]))
    counts = ", ".join(f"COUNT(*) FILTER (WHERE NOT {condition})" for condition, _ in conditions)
    for _, more in conditions:
        params |= more
    row = await litellm_db.execute(text_of(f'SELECT {counts} FROM "LiteLLM_TeamTable" t WHERE {may_use}'), params)
    return list(row.one())


async def rules_for_gateway(db: AsyncSession) -> dict[str, dict]:
    def short(steps: list[dict] | None) -> list | None:
        return steps and [[step["up_to"], step["model"]] for step in steps]

    rows = await db.execute(select(Rule.model, Rule.text_steps, Rule.media_steps))
    return {model: {"text": short(text), "media": short(media)} for model, text, media in rows}
