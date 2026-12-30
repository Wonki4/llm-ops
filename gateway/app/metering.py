"""Applies the rate limits and budgets to one request on its way to LiteLLM.

``admit`` finds the key and every model the request may call, exactly as LiteLLM will,
and counts it. The returned ``Meter`` corrects the reserved tokens afterwards, and puts what
the answer cost in the place of the money held for it. However a request ends, ``Meter.close``
lets go of what is still held then.
"""

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping, Sequence
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse

from app import rate_limit, spend
from app.cost import Answerer, Tokens, cost_of, tokens_of
from app.holds import Call, Held, calls_of, lesson_of
from app.limit_rules import (
    ALL_MODELS,
    Budget,
    Limit,
    Owner,
    budgets_for,
    hash_key,
    known,
    owner_changed,
    owner_of,
    rules_for,
)
from app.rate_limit import InUse, Missing, Refusal, Reservation, Spent
from app.usage import (
    Called,
    Expected,
    StreamUsage,
    called_models,
    expected,
    poses_as_a_server,
    read_json,
    tokens_per_call,
    usage_per_answer,
    with_stream_usage,
)

logger = logging.getLogger(__name__)

# Headers LiteLLM takes a key from, in its order (``get_api_key`` in user_api_key_auth.py).
KEY_ORDER = (
    "x-litellm-api-key",
    "authorization",
    "api-key",
    "x-api-key",
    "x-goog-api-key",
    "ocp-apim-subscription-key",
)

# What LiteLLM calls the deployment that answered, and its model.
_DEPLOYMENT, _GROUP = "x-litellm-model-id", "x-litellm-model-group"

# Each model costs up to three counters and three totals, and all together as many again.
_MAX_MODELS = 16

_MAX_NAMES = 3  # models that a refusal says one by one

# Routes that name a model without calling it.
_NOT_A_CALL = ("messages/count_tokens", "responses/input_tokens")

_PER = {"user": "user (personal keys)", "team_user": "team member", "key": "key", "team": "team"}

_READ_ON = 2.0  # seconds a finished stream has to say its usage after the client left

_IN_USE_FOR = 5  # seconds to wait for calls under way to end, as a client is told

_open: set["Meter"] = set()  # of the requests that have not ended
_background: set[asyncio.Task] = set()


async def finish(seconds: float = 3) -> None:
    """Let the last responses be counted before the gateway stops.

    The server has just cut off all that was still running, and that does not know it yet.
    """
    try:
        async with asyncio.timeout(seconds):
            while _open:
                await asyncio.sleep(0.01)
            if _background:
                await asyncio.wait(_background)
    except TimeoutError:
        logger.error("Some responses did not end. What they cost is lost")
        for meter in list(_open):
            meter.close()


def _beside(work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
    """Do something that goes on when the request is cancelled."""
    task = asyncio.create_task(work)
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


class Meter:
    """What one admitted request used: corrects the tokens held for it, and puts what it cost in the place of the
    money. To be closed however the request ends."""

    def __init__(
        self,
        path: str,
        key_hash: str,
        owner: Owner | None,
        models: list[str],
        per_call: Sequence[list[Limit]],
        calls: Sequence[Call],
        expected: Expected,
        reservation: Reservation | None,
        strip_usage: bool,
    ):
        self._path = path
        self._key_hash = key_hash
        self._owner = owner
        self._models = models  # one per call, like the limits
        self._per_call = per_call
        self._calls = calls
        self._expected = expected
        self._reservation = reservation
        self._held = reservation.held if reservation else None
        self._strip_usage = strip_usage
        self._is_passed_on = False
        _open.add(self)

    def close(self) -> None:
        """Let go of the money that is still held. Nobody waits for it, so this works while a task is cancelled."""
        _open.discard(self)
        if self._held:
            spend.charge(self._key_hash, self._owner, None, time.time(), self._let_go())

    def _let_go(self) -> Held | None:
        """What was held, for the first who asks."""
        held, self._held = self._held, None
        return held

    async def settle(self, content: bytes | None = None, headers: Mapping[str, str] | None = None) -> None:
        """Count a whole response. Without content the request failed: it used nothing and costs nothing.

        Comes back when the next call will be held against it.
        """
        payload, by = None, _answerer(headers or {})
        if content is not None:
            try:
                payload = json.loads(content)
            except (ValueError, RecursionError):
                pass
        if isinstance(payload, dict) and payload.get("status") in ("queued", "in_progress"):
            # Runs on in the background, and what it uses is never seen here.
            tokens = Tokens(self._expected.input, self._expected.output, 0, 0)
            await self._charge([(self._models, tokens)], by, is_said=False)
            return
        used = [tokens_of(self._path, usage) for usage in usage_per_answer(payload)]
        # LiteLLM answers a comma list with a list, in the order of the names.
        answers = [(self._models[i : i + 1] or self._models, tokens) for i, tokens in enumerate(used)]
        if isinstance(payload, list):
            by = by._replace(group="")  # not of all of them
        else:
            answers = [(self._models, tokens) for tokens in used]
        [total] = tokens_per_call(self._path, payload, 1)
        await asyncio.gather(
            self._correct(tokens_per_call(self._path, payload, len(self._per_call)), total),
            self._charge(answers, by, is_said=True),
        )

    async def relay(self, response: httpx.Response, close: Callable[[], Awaitable[None]]) -> AsyncIterator[bytes]:
        """Pass a stream on, and count it when it is over or the client has left.

        The end only goes to the client when it is counted. Its next call could come before that otherwise.
        """
        self._is_passed_on = True
        usage = StreamUsage(self._path, strip=self._strip_usage)
        chunks = response.aiter_bytes()
        reading: asyncio.Task | None = None
        counting: asyncio.Task | None = None
        try:
            while True:
                if usage.answered and not usage.complete:
                    # Only the usage is still to come. A client that leaves now must not stop it.
                    reading = asyncio.create_task(_next(chunks))
                    chunk = await asyncio.shield(reading)
                    reading = None
                else:
                    chunk = await anext(chunks, None)
                if chunk is None:
                    break
                passed_on = usage.feed(chunk)
                if usage.over and counting is None:
                    counting = _beside(self._count(response, usage, ended=True))
                    await asyncio.wait([counting])
                yield passed_on
            if counting is None:
                counting = _beside(self._count(response, usage, ended=True))
                await asyncio.wait([counting])
            yield usage.flush()
        finally:
            # Beside the response: nothing can be awaited here after the client hung up.
            _beside(self._stream_ended(response, chunks, reading, usage, counting, close))

    def response_ended(self, response: httpx.Response, close: Callable[[], Awaitable[None]]) -> None:
        """To be told when the response to a stream is over. A client may have left before anybody read of it."""
        if not self._is_passed_on:
            usage = StreamUsage(self._path, strip=self._strip_usage)
            _beside(self._stream_ended(response, response.aiter_bytes(), None, usage, None, close))

    async def _stream_ended(
        self,
        response: httpx.Response,
        chunks: AsyncIterator[bytes],
        reading: asyncio.Task | None,
        usage: StreamUsage,
        counting: asyncio.Task | None,
        close: Callable[[], Awaitable[None]],
    ) -> None:
        """See to it that a stream is counted, also when its client has left, and close it."""
        try:
            if counting is not None:
                await counting
                return
            if response.is_success and usage.answered and not usage.complete:
                try:
                    async with asyncio.timeout(_READ_ON):
                        while not usage.complete:
                            chunk = await (reading or _next(chunks))
                            reading = None
                            if chunk is None:
                                break
                            usage.feed(chunk)
                except (TimeoutError, httpx.HTTPError):
                    pass  # it is estimated
            await self._count(response, usage, ended=False)
        finally:
            self.close()
            await close()

    async def _count(self, response: httpx.Response, usage: StreamUsage, *, ended: bool) -> None:
        """Count a stream by what it said so far."""
        if not response.is_success:
            await self._correct([0] * len(self._per_call), 0)
            return
        tokens = tokens_of(self._path, usage.counts)
        if not usage.complete:
            if not (tokens.input or tokens.cache_read or tokens.cache_write):
                tokens = tokens._replace(input=self._expected.input)
            tokens = tokens._replace(output=max(tokens.output, usage.pieces))
        work = [self._charge([(self._models, tokens)], _answerer(response.headers), usage.complete)]
        # What broke off before it said its usage keeps the tokens held for it.
        if ended or usage.complete:
            total = usage.tokens or 0
            work.append(self._correct([total] * len(self._per_call), total))
        await asyncio.gather(*work)

    async def _correct(self, tokens: list[int], total: int) -> None:
        """Replace the tokens held against the limits by those that were used, by each call and by all together."""
        if self._reservation is None:
            return
        used: dict[Limit, int] = {}
        for limits, count in zip(self._per_call, tokens, strict=True):
            for limit in limits:
                used[limit] = total if limit.model == ALL_MODELS else used.get(limit, 0) + count
        await rate_limit.settle(self._reservation, used)

    async def _charge(self, answers: list[tuple[list[str], Tokens]], by: Answerer, is_said: bool) -> None:
        """Put what each answer cost, in the periods it ended in, in the place of what was held for them.

        ``answers`` say who may have given them. With ``is_said`` the tokens are what they said, and not estimated.
        """
        rules, now = known(), time.time()
        costs = []
        if rules is not None and rules.takes_costs:  # otherwise the backend has never said what a model costs
            outside = rules.left_out(self._owner)
            costs = [cost_of(rules, self._path, names, by, tokens, outside) for names, tokens in answers if any(tokens)]
        lessons = [lesson_of(self._calls, cost) if is_said else None for cost in costs]
        if not self._held:  # what is usual is only asked for when there is a budget
            await asyncio.gather(*(spend.charge(self._key_hash, self._owner, cost, now) for cost in costs))
            return
        *others, last = zip(costs, lessons, strict=True) if costs else [(None, None)]
        added = [spend.charge(self._key_hash, self._owner, cost, now, None, lesson) for cost, lesson in others]
        added.append(spend.charge(self._key_hash, self._owner, last[0], now, self._let_go(), last[1]))
        await asyncio.gather(*added)


def _answerer(headers: Mapping[str, str]) -> Answerer:
    return Answerer(headers.get(_DEPLOYMENT, ""), headers.get(_GROUP, ""))


async def _next(chunks: AsyncIterator[bytes]) -> bytes | None:
    return await anext(chunks, None)


def _keep_one_key(headers: dict[str, str]) -> str:
    """Drop every credential but the one LiteLLM uses, and return the key LiteLLM reads from it."""
    used = next((name for name in KEY_ORDER if headers.get(name, "").strip()), None)
    for name in KEY_ORDER:
        if name != used:
            headers.pop(name, None)
    if used is None:
        return ""
    value = headers[used]
    if value.startswith("AWS4-HMAC-SHA256"):
        found = re.search(r"Credential=Bearer\s+([^/\s,]+)", value) or re.search(r"Credential=([^/\s,]+)", value)
        return found.group(1) if found else ""
    for scheme in ("Bearer ", "bearer ", "Basic "):
        if value.startswith(scheme):
            return value.replace(scheme, "")
    return value


def key_in(headers: dict[str, str]) -> str:
    """The key LiteLLM will read, or ''."""
    return _keep_one_key(dict(headers))


async def _read(request: Request, body: bytes) -> tuple[list[str], Any]:
    """The models named in form fields, and the payload. Raises RecursionError for absurd nesting."""
    if "form" in request.headers.get("content-type", "").lower():
        async with request.form() as form:
            if form:
                fields = {k: v for k, v in form.items() if isinstance(v, str)}
                return [v for v in form.getlist("model") if isinstance(v, str)], fields
    return [], read_json(body)


class TurnedAway(JSONResponse):
    """The gateway's own answer to a request that goes no further. It takes nothing from any limit."""


def _error(path: str, status: int, kind: str, code: str, message: str, headers: dict | None = None) -> TurnedAway:
    if path.startswith("messages"):
        content = {"type": "error", "error": {"type": kind, "message": message}}
    else:
        content = {"error": {"message": message, "type": kind, "param": None, "code": code}}
    return TurnedAway(content, status_code=status, headers=headers)


def _too_deep(path: str) -> JSONResponse:
    return _error(path, 400, "invalid_request_error", "invalid_json", "The request is nested too deeply")


def _what(rule: Limit | Budget) -> str:
    if rule.model != ALL_MODELS:
        return f"model {rule.model}"
    if not rule.without:
        return "all models"
    is_few = len(rule.without) <= _MAX_NAMES
    return f"all models except {', '.join(rule.without) if is_few else f'{len(rule.without)} of them'}"


def _refused(path: str, refusal: Refusal) -> JSONResponse:
    limit = refusal.limit
    allowed, unit = (limit.rpm, "requests") if refusal.dimension == "rpm" else (limit.tpm, "tokens")
    message = (
        f"Rate limit reached for {_what(limit)}: {allowed:,} {unit} per minute per {_PER[limit.scope]}. "
        f"Try again in {refusal.retry_after} seconds."
    )
    headers = {"Retry-After": str(refusal.retry_after)}
    return _error(path, 429, "rate_limit_error", "rate_limit_exceeded", message, headers)


def _period(window: str) -> str:
    """The period of a window by its id, "10d@2026-12-20T00", in words."""
    period = window.partition("@")[0]
    if known := {"1mo": "month", "7d": "week", "1d": "day", "1h": "hour"}.get(period):
        return known
    return f"{period[:-1]} {'hours' if period.endswith('h') else 'days'}"


def _when(starts_again: str) -> str:
    """ "on 2027-01-01", or "at 18:00 on 2026-12-23 (UTC+09:00)" for one that is not at midnight."""
    day, _, moment = starts_again.partition("T")
    return f"at {moment[:5]} on {day} (UTC{moment[8:]})" if moment else f"on {day}"


def _money(budget: Budget) -> str:
    return f"${budget.nanos / 10**9:,.2f} per {_period(budget.window.id)} per {_PER[budget.scope]}"


def _spent(path: str, budget: Budget) -> JSONResponse:
    message = (
        f"Budget reached for {_what(budget)}: {_money(budget)}. It starts again {_when(budget.window.starts_again)}."
    )
    # OpenAI's and Anthropic's libraries try a 429 again unless this says that it is of no use.
    headers = {"x-should-retry": "false"}
    return _error(path, 429, "rate_limit_error", "budget_exceeded", message, headers)


def _in_use(path: str, budget: Budget) -> JSONResponse:
    message = (
        f"Budget almost reached for {_what(budget)}: calls in progress hold what is left of {_money(budget)}. "
        f"Try again in {_IN_USE_FOR} seconds."
    )
    headers = {"Retry-After": str(_IN_USE_FOR)}
    return _error(path, 429, "rate_limit_error", "budget_in_use", message, headers)


async def _acquire(
    key: str, called: Called, likely: Expected
) -> tuple[Owner | None, list[list[Limit]], list[Call], Reservation | Refusal | Spent | InUse | None]:
    """Hold a request against all that applies to its key. Also returns whose that is, the limits of each model it
    names, and what these may cost."""
    models, calls = called.models, called.calls  # all models together count the calls, not every model named
    names = list(dict.fromkeys(models))
    # One after the other: only the first has something to wait for, and that only for a new key.
    limits_of = {name: await rules_for(key, name) for name in names}
    budgets = await budgets_for(key, names)
    owner = await owner_of(key)
    per_call = [limits_of[name] for name in models]
    claims: dict[Limit, tuple[int, int]] = {}
    for limits in per_call:
        for limit in limits:
            requests, _ = claims.get(limit, (0, 0))
            requests = calls if limit.model == ALL_MODELS else requests + 1
            claims[limit] = (requests, requests * likely.reserved)
    rules = known()
    who = (owner and (owner.user or owner.team)) or hash_key(key)
    may_cost = calls_of(rules, hash_key(key), who, called, likely) if rules else []
    answer = await rate_limit.acquire(claims, budgets, may_cost)
    if isinstance(answer, Missing):
        await spend.load(answer.budgets)
        answer = await rate_limit.acquire(claims, budgets, may_cost, skip_missing=True)
    return owner, per_call, may_cost, answer


def inside(base_url: str, target: httpx.URL) -> str | None:
    """The path below /v1 that LiteLLM gets, or None for one that leads out of it."""
    prefix = f"{httpx.URL(base_url).path.rstrip('/')}/v1/"
    return target.path.removeprefix(prefix).rstrip("/") if target.path.startswith(prefix) else None


def _mistake(called: Called | None, payload: Any) -> tuple[str, str] | None:
    """Why a request is refused whatever is left of its limits: the code, and what to tell."""
    if called is None:
        return "ambiguous_model", "The query, the form and the body of a request must not name different models"
    if len(set(called.models)) > _MAX_MODELS:
        return "too_many_models", f"A request can name at most {_MAX_MODELS} models"
    if poses_as_a_server(payload):
        return "unsupported_parameter", "kv_transfer_params is only for model servers. Send the request without it"
    return None


def is_mistaken(payload: Any) -> bool:
    """Whether a request with this body is refused before it is counted."""
    return _mistake(called_models([], payload), payload) is not None


async def admit(
    request: Request, base_url: str, target: httpx.URL, headers: dict[str, str], body: bytes
) -> tuple[Meter | None, bytes] | JSONResponse:
    """Count a request, or answer why it may not pass.

    ``target`` is the URL as it will be sent: a model or a way out of /v1 hidden in the path
    shows only there. Returns the meter, if it calls a model, and the body to forward.
    ``headers`` keep a single credential.
    """
    path = inside(base_url, target)
    if path is None:
        return _error("", 404, "invalid_request_error", "not_found", "Not found")
    key = _keep_one_key(headers)
    if path in _NOT_A_CALL:
        return None, body
    try:
        in_form, payload = await _read(request, body)
    except RecursionError:
        return _too_deep(path)
    called = called_models([*target.params.get_list("model"), *in_form], payload)
    if mistake := _mistake(called, payload):
        return _error(path, 400, "invalid_request_error", *mistake)
    models = called.models
    if not key or not models:
        return None, body

    likely = expected(path, payload)
    asking = with_stream_usage(path, payload)
    try:
        rewritten = json.dumps(asking).encode() if asking is not None else body
    except RecursionError:
        return _too_deep(path)

    while True:
        owner, per_call, may_cost, answer = await _acquire(key, called, likely)
        if not isinstance(answer, Refusal | Spent | InUse) or not await owner_changed(key, owner):
            break
    if isinstance(answer, Refusal):
        return _refused(path, answer)
    if isinstance(answer, Spent):
        return _spent(path, answer.budget)
    if isinstance(answer, InUse):
        return _in_use(path, answer.budget)
    if asking is not None:
        headers.pop("content-length", None)
        headers["content-type"] = "application/json"  # it may have been a form
    strip = asking is not None
    return Meter(path, hash_key(key), owner, models, per_call, may_cost, likely, answer, strip_usage=strip), rewritten
