"""Applies the rate limits and budgets to one request on its way to LiteLLM.

``admit`` finds the key and every model the request may call, exactly as LiteLLM will,
and counts it. The returned ``Meter`` corrects the reserved tokens afterwards, and adds
what the answer cost.
"""

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse

from app import rate_limit, spend
from app.cost import Tokens, cost_of, tokens_of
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
from app.rate_limit import Missing, Refusal, Reservation, Spent
from app.usage import (
    Expected,
    StreamUsage,
    called_models,
    expected,
    poses_as_a_server,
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

DEPLOYMENT_HEADER = "x-litellm-model-id"  # LiteLLM's name for the deployment that answered

# Each model costs up to three counters and three totals, and all together as many again.
_MAX_MODELS = 16

# Routes that name a model without calling it.
_NOT_A_CALL = ("messages/count_tokens", "responses/input_tokens")

_PER = {"user": "user (personal keys)", "team_user": "team member", "key": "key", "team": "team"}

_READ_ON = 2.0  # seconds a finished stream has to say its usage after the client left

_streams = 0  # that are being passed on
_background: set[asyncio.Task] = set()


async def finish(seconds: float = 3) -> None:
    """Let the last responses be counted before the gateway stops.

    The server has just cut off the streams that were still running, and they do not know it yet.
    """
    try:
        async with asyncio.timeout(seconds):
            while _streams:
                await asyncio.sleep(0.01)
            if _background:
                await asyncio.wait(_background)
    except TimeoutError:
        logger.error("Some responses did not end. What they cost is lost")


class Meter:
    """What one admitted request used: corrects the tokens held for it, and adds what it cost."""

    def __init__(
        self,
        path: str,
        key_hash: str,
        owner: Owner | None,
        models: list[str],
        per_call: Sequence[list[Limit]],
        expected: Expected,
        reservation: Reservation | None,
        strip_usage: bool,
    ):
        self._path = path
        self._key_hash = key_hash
        self._owner = owner
        self._models = models  # one per call, like the limits
        self._per_call = per_call
        self._expected = expected
        self._reservation = reservation
        self._strip_usage = strip_usage

    async def settle(self, content: bytes | None = None, deployment: str = "") -> None:
        """Count a whole response. Without content the request failed: it used nothing and costs nothing.

        Comes back when the next call will be held against it.
        """
        payload = None
        if content is not None:
            try:
                payload = json.loads(content)
            except (ValueError, RecursionError):
                pass
        if isinstance(payload, dict) and payload.get("status") in ("queued", "in_progress"):
            # Runs on in the background, and what it uses is never seen here.
            await self._charge([(self._models, Tokens(self._expected.input, self._expected.output, 0, 0))], deployment)
            return
        used = [tokens_of(self._path, usage) for usage in usage_per_answer(payload)]
        # LiteLLM answers a comma list with a list, in the order of the names.
        answers = [(self._models[i : i + 1] or self._models, tokens) for i, tokens in enumerate(used)]
        if not isinstance(payload, list):
            answers = [(self._models, tokens) for tokens in used]
        [total] = tokens_per_call(self._path, payload, 1)
        await asyncio.gather(
            self._correct(tokens_per_call(self._path, payload, len(self._per_call)), total),
            self._charge(answers, deployment),
        )

    async def relay(self, response: httpx.Response, close: Callable[[], Awaitable[None]]) -> AsyncIterator[bytes]:
        """Pass a stream on, and count it when it is over or the client has left."""
        global _streams
        usage = StreamUsage(self._path, strip=self._strip_usage)
        chunks = response.aiter_bytes()
        reading: asyncio.Task | None = None
        ended = False
        _streams += 1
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
                yield usage.feed(chunk)
            ended = True
            yield usage.flush()
        finally:
            # Beside the response: nothing can be awaited here after the client hung up.
            task = asyncio.create_task(self._stream_ended(response, chunks, reading, usage, ended, close))
            _background.add(task)
            task.add_done_callback(_background.discard)
            _streams -= 1

    async def _stream_ended(
        self,
        response: httpx.Response,
        chunks: AsyncIterator[bytes],
        reading: asyncio.Task | None,
        usage: StreamUsage,
        ended: bool,
        close: Callable[[], Awaitable[None]],
    ) -> None:
        try:
            if not response.is_success:
                await self._correct([0] * len(self._per_call), 0)
                return
            if usage.answered and not usage.complete and not ended:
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
            tokens = tokens_of(self._path, usage.counts)
            if not usage.complete:
                if not (tokens.input or tokens.cache_read or tokens.cache_write):
                    tokens = tokens._replace(input=self._expected.input)
                tokens = tokens._replace(output=max(tokens.output, usage.pieces))
            # What broke off before it said its usage keeps the tokens held for it.
            if ended or usage.complete:
                total = usage.tokens or 0
                await self._correct([total] * len(self._per_call), total)
            await self._charge([(self._models, tokens)], response.headers.get(DEPLOYMENT_HEADER, ""))
        finally:
            await close()

    async def _correct(self, tokens: list[int], total: int) -> None:
        """Replace the tokens held against the limits by those that were used, by each call and by all together."""
        if self._reservation is None:
            return
        used: dict[Limit, int] = {}
        for limits, count in zip(self._per_call, tokens, strict=True):
            for limit in limits:
                used[limit] = total if limit.model == ALL_MODELS else used.get(limit, 0) + count
        await rate_limit.settle(self._reservation, used)

    async def _charge(self, answers: list[tuple[list[str], Tokens]], deployment: str) -> None:
        """Add what each answer cost to the periods it ended in. ``answers`` say who may have given them."""
        rules, now = known(), time.time()
        if rules is None or not rules.takes_costs:
            return  # the backend has never said what a model costs
        costs = [cost_of(rules, self._path, names, deployment, tokens) for names, tokens in answers if any(tokens)]
        await asyncio.gather(*(spend.charge(self._key_hash, self._owner, cost, now) for cost in costs))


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


def _integer(digits: str) -> int | float:
    """LiteLLM's parser reads large integers as floats. Python refuses those with thousands of digits."""
    return int(digits) if len(digits) < 20 else float(digits)


async def _read(request: Request, body: bytes) -> tuple[list[str], Any]:
    """The models named in form fields, and the payload. Raises RecursionError for absurd nesting."""
    if "form" in request.headers.get("content-type", "").lower():
        async with request.form() as form:
            if form:
                fields = {k: v for k, v in form.items() if isinstance(v, str)}
                return [v for v in form.getlist("model") if isinstance(v, str)], fields
    try:
        return [], json.loads(body, parse_int=_integer)
    except ValueError:
        return [], None  # LiteLLM refuses it


def _error(path: str, status: int, kind: str, code: str, message: str, headers: dict | None = None) -> JSONResponse:
    if path.startswith("messages"):
        content = {"type": "error", "error": {"type": kind, "message": message}}
    else:
        content = {"error": {"message": message, "type": kind, "param": None, "code": code}}
    return JSONResponse(content, status_code=status, headers=headers)


def _too_deep(path: str) -> JSONResponse:
    return _error(path, 400, "invalid_request_error", "invalid_json", "The request is nested too deeply")


def _what(rule: Limit | Budget) -> str:
    return "all models" if rule.model == ALL_MODELS else f"model {rule.model}"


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


def _spent(path: str, spent: Spent) -> JSONResponse:
    budget = spent.budget
    per = f"per {_period(budget.window.id)} per {_PER[budget.scope]}"
    message = (
        f"Budget reached for {_what(budget)}: ${budget.nanos / 10**9:,.2f} {per}. "
        f"It starts again {_when(budget.window.starts_again)}."
    )
    # OpenAI's and Anthropic's libraries try a 429 again unless this says that it is of no use.
    headers = {"x-should-retry": "false"}
    return _error(path, 429, "rate_limit_error", "budget_exceeded", message, headers)


async def _acquire(
    key: str, models: list[str], calls: int, reserved: int
) -> tuple[Owner | None, list[list[Limit]], Reservation | Refusal | Spent | None]:
    """Hold a request against all that applies to its key. Also returns whose that is, and the limits of each model.

    ``calls`` is how many calls it is. All models together count that, and not every model it names.
    """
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
            claims[limit] = (requests, requests * reserved)
    answer = await rate_limit.acquire(claims, budgets)
    if isinstance(answer, Missing):
        await spend.load(answer.budgets)
        answer = await rate_limit.acquire(claims, budgets, skip_missing=True)
    return owner, per_call, answer


async def admit(
    request: Request, base_url: str, target: httpx.URL, headers: dict[str, str], body: bytes
) -> tuple[Meter | None, bytes] | JSONResponse:
    """Count a request, or answer why it may not pass.

    ``target`` is the URL as it will be sent: a model or a way out of /v1 hidden in the path
    shows only there. Returns the meter, if it calls a model, and the body to forward.
    ``headers`` keep a single credential.
    """
    prefix = f"{httpx.URL(base_url).path.rstrip('/')}/v1/"
    if not target.path.startswith(prefix):
        return _error("", 404, "invalid_request_error", "not_found", "Not found")
    path = target.path.removeprefix(prefix).rstrip("/")
    key = _keep_one_key(headers)
    if path in _NOT_A_CALL:
        return None, body
    try:
        in_form, payload = await _read(request, body)
    except RecursionError:
        return _too_deep(path)
    called = called_models([*target.params.get_list("model"), *in_form], payload)
    if called is None:
        message = "The query, the form and the body of a request must not name different models"
        return _error(path, 400, "invalid_request_error", "ambiguous_model", message)
    models, calls = called
    if len(set(models)) > _MAX_MODELS:
        message = f"A request can name at most {_MAX_MODELS} models"
        return _error(path, 400, "invalid_request_error", "too_many_models", message)
    if poses_as_a_server(payload):
        message = "kv_transfer_params is only for model servers. Send the request without it"
        return _error(path, 400, "invalid_request_error", "unsupported_parameter", message)
    if not key or not models:
        return None, body

    likely = expected(path, payload)
    asking = with_stream_usage(path, payload)
    try:
        rewritten = json.dumps(asking).encode() if asking is not None else body
    except RecursionError:
        return _too_deep(path)

    while True:
        owner, per_call, answer = await _acquire(key, models, calls, likely.reserved)
        if not isinstance(answer, Refusal | Spent) or not await owner_changed(key, owner):
            break
    if isinstance(answer, Refusal):
        return _refused(path, answer)
    if isinstance(answer, Spent):
        return _spent(path, answer)
    if asking is not None:
        headers.pop("content-length", None)
        headers["content-type"] = "application/json"  # it may have been a form
    meter = Meter(path, hash_key(key), owner, models, per_call, likely, answer, strip_usage=asking is not None)
    return meter, rewritten
