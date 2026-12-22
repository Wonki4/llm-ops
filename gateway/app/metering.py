"""Applies the per-model rate limits to one request on its way to LiteLLM.

``admit`` finds the key and every model the request may call, exactly as LiteLLM will,
and counts it. The returned ``Meter`` corrects the reserved tokens afterwards.
"""

import asyncio
import json
import re
from collections.abc import Sequence
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse

from app import rate_limit
from app.limit_rules import Limit, rules_for
from app.rate_limit import Refusal, Reservation
from app.usage import StreamUsage, called_models, expected, tokens_per_call, with_stream_usage

# Headers LiteLLM takes a key from, in its order (``get_api_key`` in user_api_key_auth.py).
KEY_ORDER = (
    "x-litellm-api-key",
    "authorization",
    "api-key",
    "x-api-key",
    "x-goog-api-key",
    "ocp-apim-subscription-key",
)

# Each model costs up to three counters.
_MAX_MODELS = 16

# Routes that name a model without calling it.
_NOT_A_CALL = ("messages/count_tokens", "responses/input_tokens")

_PER = {"user": "user (personal keys)", "team_user": "team member", "key": "key", "team": "team"}

_background: set[asyncio.Task] = set()


async def finish(seconds: float = 3) -> None:
    """Let the last responses be counted before the gateway stops."""
    if _background:
        await asyncio.wait(_background, timeout=seconds)


class Meter:
    """The reserved tokens of one admitted request."""

    def __init__(self, reservation: Reservation, per_call: Sequence[list[Limit]], strip_usage: bool):
        self._reservation = reservation
        self._per_call = per_call
        self._strip_usage = strip_usage

    async def settle(self, content: bytes | None = None) -> None:
        """Count what a whole response used. Without content the request failed and used nothing."""
        payload = None
        if content is not None:
            try:
                payload = json.loads(content)
            except (ValueError, RecursionError):
                pass
        if isinstance(payload, dict) and payload.get("status") in ("queued", "in_progress"):
            return  # runs on in the background, and what it uses is never seen here
        await self._settle(tokens_per_call(payload, len(self._per_call)))

    def stream(self) -> StreamUsage:
        return StreamUsage(strip=self._strip_usage)

    def stream_ended(self, usage: StreamUsage, complete: bool) -> None:
        """Count what a stream used. One that broke off before it said so keeps its reservation.

        Runs beside the response: after a client hung up nothing can be awaited here.
        """
        if not complete and usage.tokens is None:
            return
        task = asyncio.create_task(self._settle([usage.tokens or 0] * len(self._per_call)))
        _background.add(task)
        task.add_done_callback(_background.discard)

    async def _settle(self, tokens: list[int]) -> None:
        used: dict[Limit, int] = {}
        for limits, count in zip(self._per_call, tokens, strict=True):
            for limit in limits:
                used[limit] = used.get(limit, 0) + count
        await rate_limit.settle(self._reservation, used)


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


def _refused(path: str, refusal: Refusal) -> JSONResponse:
    limit = refusal.limit
    allowed, unit = (limit.rpm, "requests") if refusal.dimension == "rpm" else (limit.tpm, "tokens")
    message = (
        f"Rate limit reached for model {limit.model}: {allowed:,} {unit} per minute per {_PER[limit.scope]}. "
        f"Try again in {refusal.retry_after} seconds."
    )
    headers = {"Retry-After": str(refusal.retry_after)}
    return _error(path, 429, "rate_limit_error", "rate_limit_exceeded", message, headers)


async def admit(
    request: Request, base_url: str, target: httpx.URL, headers: dict[str, str], body: bytes
) -> tuple[Meter | None, bytes] | JSONResponse:
    """Count a request, or answer why it may not pass.

    ``target`` is the URL as it will be sent: a model or a way out of /v1 hidden in the path
    shows only there. Returns the meter, if tokens are counted, and the body to forward.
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
    models = called_models([*target.params.get_list("model"), *in_form], payload)
    if len(set(models)) > _MAX_MODELS:
        message = f"A request can name at most {_MAX_MODELS} models"
        return _error(path, 400, "invalid_request_error", "too_many_models", message)
    if not key or not models:
        return None, body

    names = list(dict.fromkeys(models))
    rules = dict(zip(names, await asyncio.gather(*(rules_for(key, n) for n in names)), strict=True))
    per_call = [rules[name] for name in models]
    tokens = expected(path, payload).reserved
    claims: dict[Limit, tuple[int, int]] = {}
    for limits in per_call:
        for limit in limits:
            requests, reserved = claims.get(limit, (0, 0))
            claims[limit] = (requests + 1, reserved + tokens)

    counts_tokens = any(limit.tpm is not None for limit in claims)
    asking = with_stream_usage(path, payload) if counts_tokens else None
    try:
        rewritten = json.dumps(asking).encode() if asking is not None else body
    except RecursionError:
        return _too_deep(path)

    answer = await rate_limit.acquire(claims)
    if isinstance(answer, Refusal):
        return _refused(path, answer)
    if answer is None or not counts_tokens:
        return None, body
    if asking is not None:
        headers.pop("content-length", None)
        headers["content-type"] = "application/json"  # it may have been a form
    return Meter(answer, per_call, strip_usage=asking is not None), rewritten
