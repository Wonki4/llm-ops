"""Which limits and budgets apply to a call, and what the backend knows about models.

The backend knows the rules and whose a key is. Asking it about every user and model would
cost more than the calls themselves, so the gateway keeps both: all rules, read again twice
a minute, and the owner of every key it has seen. Finding the rules of a call is then a few
dictionary lookups, however many people call.

The backend cannot block a request: what is known stays in use for a while without it, and
after that requests go through. The log says so.
"""

import asyncio
import hashlib
import json
import logging
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Collection, Container, Iterator, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from math import inf
from sys import intern
from time import monotonic, time
from typing import Any, NamedTuple

import httpx

from app.batch import Batch
from app.config import settings
from app.shards import part_of

logger = logging.getLogger(__name__)

_RULES_TTL = 30.0  # seconds a changed rule needs to arrive
_READ_AHEAD = 10.0  # rules are read this long before that, so that a busy gateway never waits for them
_RULES_MAX_AGE = 600.0  # how old rules may get while the backend cannot answer
_OWNER_TTL = 600.0  # a key hardly ever changes hands
_PERSONAL_OWNER_TTL = 60.0  # but people come into groups and leave them. LiteLLM remembers what they may use as long.
_UNKNOWN_TTL = 30.0  # for keys LiteLLM does not know
_ASK_AGAIN = 5.0  # pause after the backend failed to answer
PATIENCE = 2.0  # seconds a request waits for keys or totals, however many others wait too
_MAX_OWNERS = 200_000
_OWNERS_AT_ONCE = 1000  # the most the backend takes
_GATHER_AGING = 1.0  # owners to check again are collected for this long

_TIMEOUT = httpx.Timeout(3.0, connect=1.0)

Whose = tuple[str, str, str, str]  # whose rule it is: scope, team, user and key
Candidates = list[list[Whose]]  # most specific first. Of several in one step the largest counts.
Rate = tuple[int | None, int | None]  # RPM and TPM
_ANYONE = ("", "", "")
ALL_MODELS = "*"  # a limit or a budget over all models together

# How LiteLLM lists a model to Claude Code (``proxy/common_utils/model_listing_utils.py``). It turns
# such a name back before it routes a call.
_PICKER_PREFIX = "claude-router-"
_LONG_CONTEXT = "[1m]"

# The longest model name of a rule, up to 4 bytes per character, in hex and with both marks.
_MAX_NAME = len(_PICKER_PREFIX) + 256 * 4 * 2 + len(_LONG_CONTEXT)


@dataclass(frozen=True)
class Limit:
    scope: str  # user | team_user | key | team
    subject: str
    model: str
    rpm: int | None
    tpm: int | None
    part: int  # where Redis has the counter
    without: tuple[str, ...] = ()  # the models that a limit over all models leaves out


class Owner(NamedTuple):
    """Whose a key is. An empty string means it has none."""

    user: str
    team: str
    groups: tuple[str, ...] = ()  # for a personal key what the person was given: access groups, single models too


class InputRule(NamedTuple):
    """Which model answers a call to another one, by the length of its input: (up to so many tokens, model), the
    shortest first. The last row has no limit."""

    text: tuple[tuple[int | None, str], ...]
    media: tuple[tuple[int | None, str], ...] | None  # for images and files, where they have rows of their own
    # The addresses of the called model that count tokens, each with the server's name for the model. Without one the
    # length is guessed.
    count_at: tuple[tuple[str, str], ...] = ()


class Window(NamedTuple):
    """The time from one start of a budget to the next. The backend decides when that is."""

    id: str
    starts_at: float
    ends_at: float
    starts_again: str  # a date, or a moment where that is not midnight


class Amount(NamedTuple):
    """The money of a budget, as the backend sends it."""

    nanos: int | None
    cycle: str
    outside: bool  # its model does not count in the totals of the person


@dataclass(frozen=True)
class Budget:
    scope: str
    subject: str
    model: str  # "*" = all models together
    nanos: int  # nano-dollars a period
    who: tuple[str, str, str]  # the subject as team, user and key
    window: Window  # the period it is in
    part: int  # where Redis has the total
    without: tuple[str, ...] = ()  # the models that a budget over all models leaves out

    @property
    def counts(self) -> str:
        """What its total is of: a model, "*", or '*["glm-vision"]' for all models without some."""
        if not self.without:
            return self.model
        return self.model + json.dumps(self.without, ensure_ascii=False, separators=(",", ":"))


def hash_key(key: str) -> str:
    """The form LiteLLM stores a key in. The key itself never leaves the gateway for the backend."""
    return hashlib.sha256(key.encode()).hexdigest()


def part_for(key_hash: str, owner: Owner | None) -> int:
    """Where Redis has all that a call is held against: with the team of its key, or with the person."""
    return part_of(owner and (owner.team or owner.user) or key_hash)


async def rules_for(key: str, name: str) -> list[Limit]:
    """The limits a call with ``key`` to ``name`` has to stay within: of every model it may reach, and of all models."""
    rules = await current_rules()
    models = _with_rules([name], rules, rules.of_model) if rules else []
    if not models:
        return []
    key_hash = hash_key(key)
    owner = await _owner_of(key_hash)
    if owner is None:
        return []
    limits, part, left_out = [], part_for(key_hash, owner), rules.left_out(owner)
    for model in models:
        of_model, budgets = rules.of_model[model], rules.budgets.get(model, {})
        for scope, subject, candidates in rules.subjects(key_hash, owner):
            if not (found := next(_that_have(candidates, of_model), None)):
                continue
            without = _without(model, found, left_out)
            if without and rules.only_reaches([name], without):
                continue
            # The groups that take the model out of the total come first here as well, as with the budgets.
            first = [whose for whose in found if whose in budgets and budgets[whose].outside]
            rpm, tpm = _largest_rate([of_model[whose] for whose in first or found])
            if rpm is not None or tpm is not None:
                limits.append(Limit(scope, subject, model, rpm, tpm, part, without))
    return limits


async def budgets_for(key: str, names: Sequence[str]) -> list[Budget]:
    """The budgets a call with ``key`` has to stay within: of every model it may reach, and of all models."""
    rules = await current_rules()
    if not rules or not rules.budgets:
        return []
    models = _with_rules(names, rules, rules.budgets)
    if not models or (owner := await owner_of(key)) is None:
        return []
    budgets = rules.budgets_of(hash_key(key), owner, models, time())
    return [b for b in budgets if not (b.without and rules.only_reaches(names, b.without))]


def _that_have(candidates: Candidates, of_model: Container[Whose]) -> Iterator[list[Whose]]:
    """The steps with a rule for the model, each without those that have none."""
    for step in candidates:
        if found := [whose for whose in step if whose in of_model]:
            yield found


def _without(model: str, found: list[Whose], left_out: tuple[str, ...]) -> tuple[str, ...]:
    """What the rule leaves out that is ``found`` for the model. One over all models that was set for a single key
    is about everything the key does."""
    return left_out if model == ALL_MODELS and not found[0][3] else ()


def _largest_rate(rates: Sequence[Rate]) -> Rate:
    """RPM and TPM each for itself. None is no limit, so it is the largest."""
    rpms, tpms = zip(*rates, strict=True)
    return None if None in rpms else max(rpms), None if None in tpms else max(tpms)


def _with_rules(names: Sequence[str], rules: "Rules", of_model: Container[str]) -> list[str]:
    """What is held against a call to these names: the models it may reach and all together, each once."""
    meant = (model for name in names if len(name) <= _MAX_NAME for model in rules.meant_by(name))
    return [model for model in dict.fromkeys([*meant, ALL_MODELS]) if model in of_model]


async def owner_of(key: str) -> Owner | None:
    """None when the key is unknown."""
    return await _owner_of(hash_key(key))


def known() -> "Rules | None":
    """What the backend said last, however long ago. Costs are worked out with it even when rules are too old."""
    return _rules


# ─── Asking the backend ───────────────────────────────────────

# Set while the backend does not answer. Nobody waits for it then, and it is asked again now and then.
_ask_again_at = 0.0


async def ask_backend(
    method: str,
    path: str,
    read: Callable[[dict], Any],
    *,
    timeout: httpx.Timeout = _TIMEOUT,
    apart: bool = False,
    **request: Any,
) -> Any:
    """What ``read`` makes of the answer. None when there is none.

    ``apart`` is for work beside the requests. When that fails the backend may still know keys
    and rules, so it neither starts the pause nor waits for its end.
    """
    global _ask_again_at
    if monotonic() < _ask_again_at and not apart:
        return None
    try:
        async with httpx.AsyncClient(timeout=timeout, verify=settings.ssl_context) as client:
            resp = await client.request(
                method,
                f"{settings.backend_base_url.rstrip('/')}/api/external/{path}",
                headers={"X-Api-Key": settings.backend_api_key},
                **request,
            )
        resp.raise_for_status()
        answer = read(resp.json())
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        if not apart:
            _ask_again_at = monotonic() + _ASK_AGAIN
        logger.warning("The backend did not answer about %s, going on with what is known: %r", path, e)
        return None
    if not apart:
        _ask_again_at = 0.0
    return answer


# ─── The rules ────────────────────────────────────────────────


@dataclass(frozen=True)
class Rules:
    # Limits and budgets by model, then by whose they are.
    of_model: dict[str, dict[Whose, Rate]]
    budgets: dict[str, dict[Whose, Amount]]
    # What LiteLLM serves, by each of the names it takes for it.
    models: frozenset[str]
    by_deployment_id: dict[str, str]
    by_target: dict[str, list[str]]  # litellm_params.model
    # By deployment id: dollars per token for input, output, cache read and cache write.
    prices: dict[str, tuple[float, ...]]
    windows: dict[str, list[Window]]  # by cycle: this one and the next ones
    groups: frozenset[str]  # the access groups that have rules
    places: dict[str, dict[str, int]]  # by model: which of these groups has the budget that comes first, from 0
    input_rules: dict[str, InputRule]  # by the model that is called
    takes_costs: bool  # a backend older than this gateway does not
    read_at: float
    aliases: dict[str, list[str]] = field(default_factory=dict)  # by deployment id: LiteLLM's other names for its model

    @cached_property
    def deployments(self) -> dict[str, list[str]]:
        """By every name that LiteLLM lists. An alias has those of the model it stands for."""
        found = defaultdict(list)
        for deployment, model in self.by_deployment_id.items():
            for name in (model, *self.aliases.get(deployment, ())):
                found[name].append(deployment)
        return dict(found)

    @cached_property
    def dearest(self) -> dict[str, tuple[float, ...]]:
        """By model: the highest of each price of its deployments. Nobody knows before which one answers."""
        of_model = defaultdict(list)
        for model, deployments in self.deployments.items():
            of_model[model] += (rates for deployment in deployments if (rates := self.prices.get(deployment)))
        return {
            model: tuple(max((x for x in of_kind if 0 < x < inf), default=0.0) for of_kind in zip(*found, strict=True))
            for model, found in of_model.items()
            if found
        }

    def window(self, cycle: str, now: float) -> Window | None:
        """The one ``now`` is in. None when the backend has been away for too long to know."""
        return next((w for w in self.windows.get(cycle, []) if now < w.ends_at), None)

    def subjects(self, key_hash: str, owner: Owner) -> Iterator[tuple[str, str, Candidates]]:
        """What a call counts for: the scope, the subject its counter belongs to, and whose rule it takes. The
        backend's ``pick`` does the same for the screens.
        """
        user, team = owner.user, owner.team
        if user and not team:  # personal keys only
            # A group's rule has the name of the group in the place of the team.
            groups = [("group", name, "", "") for name in owner.groups if name in self.groups]
            yield "user", user, [[("user", "", user, "")], groups, [("user", *_ANYONE)]]
        if user and team:
            of_team = [("team_user", team, user, "")], [("team_user", team, "", "")]
            yield "team_user", f"{team}:{user}", [*of_team, [("team_user", *_ANYONE)]]
        yield "key", key_hash, [[("key", "", "", key_hash)], [("key", *_ANYONE)]]
        if team:
            yield "team", team, [[("team", team, "", "")], [("team", *_ANYONE)]]

    def budgets_of(self, key_hash: str, owner: Owner | None, models: Sequence[str], now: float) -> list[Budget]:
        """The budgets of these models that hold whoever has the key. Without an owner those of the key alone."""
        subjects = list(self.subjects(key_hash, owner or Owner("", "")))
        budgets, part, left_out = [], part_for(key_hash, owner), self.left_out(owner)
        for model in models:
            of_model = self.budgets.get(model, {})
            for scope, subject, candidates in subjects:
                if not (found := next(_that_have(candidates, of_model), None)):
                    continue
                nanos, cycle, _ = self._first(model, found)
                if nanos is not None and (window := self.window(cycle, now)):
                    without = _without(model, found, left_out)
                    budgets.append(Budget(scope, subject, model, nanos, candidates[0][0][1:], window, part, without))
        return budgets

    def _first(self, model: str, found: list[Whose]) -> Amount:
        """Several are groups. The backend says which comes first, whatever their periods."""
        places = self.places.get(model, {})
        return self.budgets[model][min(found, key=lambda whose: places.get(whose[1], inf))]

    @cached_property
    def _outside(self) -> dict[Whose, list[str]]:
        """The models that a budget takes out of the total, by whose budget it is."""
        found = defaultdict(list)
        for model, of_model in self.budgets.items():
            for whose, amount in of_model.items():
                if amount.outside:
                    found[whose].append(model)
        return dict(found)

    def left_out(self, owner: Owner | None) -> tuple[str, ...]:
        """The models that do not count in the totals of a person. For each the budget that applies says so.

        In a team nothing is left out: LiteLLM holds its totals as well, and cannot do that.
        """
        if not self._outside or owner is None or not owner.user or owner.team:
            return ()
        _, _, candidates = next(self.subjects("", owner))
        perhaps = {model for step in candidates for whose in step for model in self._outside.get(whose, ())}
        applied = {model: next(_that_have(candidates, self.budgets[model])) for model in perhaps}
        return tuple(sorted(model for model, found in applied.items() if self._first(model, found).outside))

    def only_reaches(self, names: Sequence[str], models: Collection[str]) -> bool:
        """Whether a call to these names cannot end at any other model, as far as LiteLLM's names tell.

        An alias is not enough: the model it stands for has to be one of them too. LiteLLM does not list every alias,
        so a name it does not list may end anywhere.
        """

        def is_one(model: str) -> bool:
            if model not in models or self.models and model not in self.models:
                return False
            return all(self.by_deployment_id[d] in models for d in self.deployments.get(model, ()))

        return all(len(name) <= _MAX_NAME and all(map(is_one, self.meant_by(name))) for name in names)

    def meant_by(self, name: str) -> list[str]:
        """The models a request may mean by ``name``, most likely first.

        LiteLLM also takes a deployment's id, its model string, and the names it shows to Claude
        Code. A name it does not list may be an alias, so every form of that may have rules.
        """
        forms = _forms(name)
        for form in forms:
            if form in self.models:
                return [form]
            if form in self.by_deployment_id:
                return [self.by_deployment_id[form]]
        return self.by_target.get(name) or forms

    def input_rule(self, name: str) -> tuple[str, InputRule] | None:
        """The model that is called by ``name``, and its rule for the input. None without one.

        Only LiteLLM's models have such rules: not the id of a deployment, and no name LiteLLM does not list.
        """
        if len(name) > _MAX_NAME:
            return None
        for form in _forms(name):
            if form in self.models or not self.models and form in self.input_rules:
                return (form, self.input_rules[form]) if form in self.input_rules else None
            if form in self.by_deployment_id:
                return None
        return None


def _forms(name: str) -> list[str]:
    """The name as given, and what is left of it without the marks for Claude Code."""
    plain = name[: -len(_LONG_CONTEXT)] if name.lower().endswith(_LONG_CONTEXT) else name
    forms = [name, plain]
    if plain.startswith(_PICKER_PREFIX):
        try:
            forms.append(bytes.fromhex(plain.removeprefix(_PICKER_PREFIX)).decode())
        except ValueError:
            pass
    return list(dict.fromkeys(forms))


_rules: Rules | None = None
_reading: asyncio.Task | None = None


async def current_rules() -> Rules | None:
    global _reading
    now = monotonic()
    age = now - _rules.read_at if _rules else float("inf")
    if age >= _RULES_TTL - _READ_AHEAD and _reading is None and now >= _ask_again_at:
        _reading = asyncio.create_task(_read_rules())
    if age >= _RULES_TTL and _reading is not None and not _ask_again_at:
        await asyncio.shield(_reading)
    return _rules if _rules and monotonic() - _rules.read_at < _RULES_MAX_AGE else None


def _input_rule(sent: dict, before: InputRule | None) -> InputRule:
    steps = (rows and tuple((up_to, model) for up_to, model in rows) for rows in (sent["text"], sent["media"]))
    count_at = sent.get("count_at", ())  # a backend older than this gateway does not send it
    if count_at is None:  # it has just started and cannot reach LiteLLM
        count_at = before.count_at if before else ()
    return InputRule(*steps, tuple((url, name) for url, name in count_at))


async def _read_rules() -> None:
    global _rules, _reading
    asked_at = monotonic()

    def read(answer: dict) -> Rules:
        of_model, budgets = defaultdict(dict), defaultdict(dict)
        for r in answer["rules"]:
            of_model[r["model"]][r["scope"], r["team_id"], r["user_id"], r["key_hash"]] = (r["rpm"], r["tpm"])
        for b in answer.get("budgets", []):  # a backend older than this gateway sends none
            of_whom = b["scope"], b["team_id"], b["user_id"], b["key_hash"]
            budgets[b["model"]][of_whom] = Amount(b["nanos"], intern(b["cycle"]), b.get("outside_total", False))
        if (names := answer["names"]) is not None:
            known = frozenset(names["models"]), names["by_deployment_id"], names["by_target"]
            aliases = names.get("aliases", {})  # a backend older than this gateway sends none
        elif _rules:  # a backend that has just started and cannot reach LiteLLM
            known, aliases = (_rules.models, _rules.by_deployment_id, _rules.by_target), _rules.aliases
        else:
            known, aliases = (frozenset(), {}, {}), {}
        if (prices := answer.get("prices")) is not None:
            prices = {deployment: tuple(map(float, p)) for deployment, p in prices.items()}
        else:
            prices = _rules.prices if _rules else {}
        windows = {
            cycle: [Window(name, float(start), float(end), says) for name, start, end, says in found]
            for cycle, found in answer.get("windows", {}).items()
        }
        rules = *answer["rules"], *answer.get("budgets", [])
        groups = frozenset(intern(r["team_id"]) for r in rules if r["scope"] == "group")
        if (ranked := answer.get("budget_groups")) is None:  # an older backend, where an order of the groups counts
            ranked = dict.fromkeys(budgets, answer.get("groups", []))
        places = {model: {name: place for place, name in enumerate(names)} for model, names in ranked.items()}
        before = _rules.input_rules if _rules else {}
        # A backend older than this gateway sends none.
        input_rules = {model: _input_rule(r, before.get(model)) for model, r in answer.get("input_rules", {}).items()}
        takes_costs = "budgets" in answer
        return Rules(
            dict(of_model),
            dict(budgets),
            *known,
            prices,
            windows,
            groups,
            places,
            input_rules,
            takes_costs,
            asked_at,
            aliases,
        )

    try:
        _rules = await ask_backend("GET", "rate-limits", read) or _rules
    finally:
        _reading = None


# ─── Whose a key is ───────────────────────────────────────────

# By key hash: the owner, and when to check again. None for a key LiteLLM does not know.
_owners: OrderedDict[str, tuple[Owner | None, float]] = OrderedDict()


# Known keys the backend is being asked about again.
_checks: dict[str, asyncio.Future] = {}


async def _owner_of(key_hash: str) -> Owner | None:
    """Only a new key waits for the backend. A known one is used as it was while it is checked again."""
    if key_hash not in _owners:
        answer = _new_keys.ask(key_hash)
        if _ask_again_at:
            return None
        await asyncio.wait({answer}, timeout=PATIENCE)
        return answer.result() if answer.done() else None
    owner, check_at = _owners[key_hash]
    if monotonic() >= check_at:
        _owners[key_hash] = owner, monotonic() + _UNKNOWN_TTL  # asked once, not by every call
        _checks[key_hash] = check = _aging_keys.ask(key_hash)
        check.add_done_callback(lambda _: _checks.pop(key_hash, None))
    return owner


async def owner_changed(key: str, owner: Owner | None) -> bool:
    """Whether the key has come to somebody else than ``owner``, or its person into other groups.

    To be asked before a call is refused: whoever was put into a group an hour ago is still known without it. Waits
    for a check that is under way, and starts none.
    """
    key_hash = hash_key(key)
    if check := _checks.get(key_hash):
        await asyncio.wait({check}, timeout=PATIENCE)
    now, _ = _owners.get(key_hash, (None, 0.0))
    return now is not None and now != owner


def _ttl(owner: Owner | None) -> float:
    if owner is None:
        return _UNKNOWN_TTL
    return _OWNER_TTL if owner.team else _PERSONAL_OWNER_TTL


async def _read_owners(key_hashes: list[str]) -> list[Owner | None]:
    asked = list(dict.fromkeys(key_hashes))

    def one(user: str, team: str, groups: Sequence[str] = ()) -> Owner:  # an older backend sends no groups
        return Owner(user, intern(team), tuple(map(intern, groups)))

    def read(answer: dict) -> dict[str, Owner | None]:
        found = answer["owners"]
        return {h: one(*found[h]) if h in found else None for h in asked}

    owners = await ask_backend("POST", "key-owners", read, json={"key_hashes": asked})
    if owners is None:
        return [None] * len(key_hashes)
    for key_hash, owner in owners.items():
        _owners[key_hash] = owner, monotonic() + _ttl(owner)
        _owners.move_to_end(key_hash)
    while len(_owners) > _MAX_OWNERS:
        _owners.popitem(last=False)  # the one checked longest ago
    return [owners[h] for h in key_hashes]


def forget() -> None:
    """Start over, as in a new process."""
    global _ask_again_at, _rules, _reading, _new_keys, _aging_keys
    _ask_again_at, _rules, _reading = 0.0, None, None
    _owners.clear()
    _checks.clear()
    _new_keys = Batch(_read_owners, _OWNERS_AT_ONCE)
    _aging_keys = Batch(_read_owners, _OWNERS_AT_ONCE, gather=_GATHER_AGING)


_new_keys: Batch
_aging_keys: Batch
forget()
