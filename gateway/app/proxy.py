"""Reverse proxy for LiteLLM inference endpoints (/v1/*).

Transparently forwards all /v1/* requests to the LiteLLM proxy so that
SDK users have a single inference endpoint.  Streaming (SSE) responses are
relayed in real time.
"""

import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from functools import partial
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from app import input_rules, metering, rate_limit, sso
from app.config import settings
from app.trusted_system import resolve_system_key

router = APIRouter(tags=["inference"])

_LITELLM_BASE = settings.litellm_base_url.rstrip("/")

# Inference can take a long time (long outputs, thinking models).
_TIMEOUT = httpx.Timeout(connect=10.0, read=600.0, write=30.0, pool=10.0)

# Says which model was called, where a rule for the input chose it.
_MODEL_HEADER = "x-gateway-model"
# And how long the gateway took the input for. "by=server" when the model server counted it, else "by=estimate".
_LENGTH_HEADER = "x-gateway-input-tokens"
# What a key gets that may not call, or is over a limit or a budget.
_REFUSED = (401, 403, 429)
_PLAIN = "".join(map(chr, range(0x20, 0x7F))).replace("%", "")  # what a header can carry as it is

# LiteLLM's name for the refusal of a model server that takes no input this long.
_TOO_LONG = b"ContextWindowExceededError"

# Hop-by-hop headers that must NOT be forwarded between proxy hops.
_HOP_HEADERS = frozenset(
    {
        "host",
        "connection",
        "keep-alive",
        "transfer-encoding",
        "te",
        "trailer",
        "upgrade",
        "proxy-authorization",
        "proxy-authenticate",
    }
)

# LiteLLM virtual keys must start with this prefix.
_KEY_PREFIX = "sk-"

# Headers LiteLLM reads the virtual key from (lowercased).  Different clients
# use different ones, so we normalise the credential in every recognised header.
#   authorization      -> OpenAI / Cohere / Mistral / OpenAI-compatible SDKs
#   x-api-key          -> Anthropic SDK
#   api-key            -> Azure OpenAI SDK
#   x-goog-api-key     -> Google AI Studio (Gemini)
#   x-litellm-api-key  -> LiteLLM custom header
_CREDENTIAL_HEADERS = frozenset(
    {
        "authorization",
        "x-api-key",
        "api-key",
        "x-goog-api-key",
        "x-litellm-api-key",
    }
)
# Azure API Management.  LiteLLM takes a key from here too, but it may also be the one
# the API management asks for itself, so it does not count as a credential of its own.
_KEY_HEADERS = _CREDENTIAL_HEADERS | {"ocp-apim-subscription-key"}

# Where LiteLLM finds the key in an AWS SigV4 value (LangChain sends one for Bedrock).
_AWS_CREDENTIAL = re.compile(r"(Credential=(?:Bearer\s+)?)([^/\s,]+)")


def _ensure_sk(token: str) -> str:
    """Prepend the ``sk-`` prefix to a bare key when it is missing."""
    token = token.strip()
    if token and not token.startswith(_KEY_PREFIX):
        return f"{_KEY_PREFIX}{token}"
    return token


def _ensure_sk_credential(value: str) -> str:
    """Inject the ``sk-`` prefix into a credential header value.

    Handles bare keys (``mykey``), ``Bearer`` values (``Bearer mykey``) and the
    key in an AWS SigV4 value, whose signature LiteLLM does not check.  ``Basic``
    (Langfuse) is left untouched, as the prefix would break it.
    """
    scheme, _, token = value.partition(" ")
    if token and scheme.lower() == "bearer":
        # LiteLLM knows only these two spellings.
        return f"{scheme if scheme in ('Bearer', 'bearer') else 'Bearer'} {_ensure_sk(token)}"
    if value.startswith("AWS4-HMAC-SHA256"):
        return _AWS_CREDENTIAL.sub(lambda m: m[1] + _ensure_sk(m[2]), value)
    if scheme == "Basic" and token:
        return value
    return _ensure_sk(value)


def _forward_headers(headers: dict[str, str]) -> dict[str, str]:
    """Filter hop-by-hop headers and normalise auth credentials.

    LiteLLM only accepts virtual keys prefixed with ``sk-``.  Clients send the
    key via different headers and may omit the prefix, so inject ``sk-`` into
    every recognised credential header before forwarding upstream.
    """
    fwd = {k: v for k, v in headers.items() if k.lower() not in _HOP_HEADERS}
    for name, value in fwd.items():
        if name.lower() in _KEY_HEADERS:
            fwd[name] = _ensure_sk_credential(value)
    return fwd


def _has_credential(headers: dict[str, str]) -> bool:
    """Whether the request already carries a recognised LiteLLM credential."""
    return any(name.lower() in _CREDENTIAL_HEADERS and value.strip() for name, value in headers.items())


def _bearer_token(value: str) -> str:
    """The token of a ``Bearer`` authorization value, else ''."""
    scheme, _, token = value.strip().partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _auth_error(status_code: int, message: str) -> Response:
    return Response(
        content=json.dumps({"error": {"message": message, "type": "auth_error"}}).encode(),
        status_code=status_code,
        media_type="application/json",
    )


def _unauthorized() -> Response:
    return _auth_error(401, "Unauthorized system")


def _response_headers(headers: httpx.Headers) -> dict[str, str]:
    """Filter upstream response headers for the client."""
    return {k: v for k, v in headers.items() if k.lower() not in _HOP_HEADERS and k.lower() != "content-length"}


class _Metered(StreamingResponse):
    """Ends its generator together with the response, and tells the meter.

    A client that leaves while something is sent to it would otherwise keep the generator, and with
    it the connection to LiteLLM and the count, until Python clears it away.
    """

    def __init__(self, meter: metering.Meter, upstream: httpx.Response, close: Callable[[], Awaitable[None]], **more):
        super().__init__(content=meter.relay(upstream, close), **more)
        self._ended = partial(meter.response_ended, upstream, close)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._ended()

    async def stream_response(self, send: Send) -> None:
        try:
            await super().stream_response(send)
        finally:
            await self.body_iterator.aclose()


@router.api_route(
    "/v1/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
)
async def proxy_inference(request: Request, path: str) -> Response:
    """Transparent reverse proxy to LiteLLM for all ``/v1/*`` endpoints.

    * Forwards the ``Authorization`` header (LiteLLM virtual key) as-is,
      or swaps a forwarded Keycloak token for the user's SSO key.
    * Detects ``text/event-stream`` responses and relays SSE chunks in
      real time via :class:`StreamingResponse`.
    * Non-streaming responses are read in full and returned directly.
    * Calls another model where a rule for the input says so.
    * Refuses requests over a rate limit or budget when Redis is configured.
    """

    # ── Build target URL ─────────────────────────────────────────
    target_url = f"{_LITELLM_BASE}/v1/{path}"
    if request.url.query:
        target_url += f"?{request.url.query}"

    # ── Forward headers & body ───────────────────────────────────
    incoming = dict(request.headers)
    fwd_headers = _forward_headers(incoming)

    # ── Keycloak SSO auth ────────────────────────────────────────
    # A web app forwarded its user's Keycloak access token: swap it for the
    # user's (or the selected team's) SSO key. The Keycloak token and the
    # team selector never reach LiteLLM, and the SSO key is the only
    # credential forwarded.
    bearer = _bearer_token(incoming.get("authorization", ""))
    if bearer and sso.is_enabled() and sso.looks_like_keycloak_token(bearer):
        team_header = settings.team_header.lower()
        team_id = incoming.get(team_header, "").strip() or None
        try:
            key = await sso.resolve_user_key(bearer, team_id)
        except sso.SsoAuthError as e:
            return _auth_error(e.status_code, e.message)
        for name in [n for n in fwd_headers if n.lower() in _CREDENTIAL_HEADERS or n.lower() == team_header]:
            del fwd_headers[name]
        fwd_headers["authorization"] = f"Bearer {_ensure_sk(key)}"

    # ── Keyless trusted-system auth ──────────────────────────────
    # No LiteLLM credential, but a system id + shared secret were presented:
    # resolve them to the system's virtual key (identity, e.g. emp-no, is left
    # in place for LiteLLM end-user tracking).
    if not _has_credential(incoming):
        system_id = incoming.get(settings.system_id_header.lower(), "").strip()
        secret = incoming.get(settings.system_secret_header.lower(), "").strip()
        if system_id and secret:
            key = await resolve_system_key(system_id, secret)
            if key is None:
                return _unauthorized()
            fwd_headers["authorization"] = f"Bearer {_ensure_sk(key)}"
            # Never forward the shared secret (or system id) upstream.
            fwd_headers.pop(settings.system_secret_header.lower(), None)
            fwd_headers.pop(settings.system_id_header.lower(), None)

    body = await request.body()

    # ── Rules for the input ──────────────────────────────────────
    # Each model is called like any other: with its limits, its budget and what the key may use.
    choice = None
    if request.method == "POST":
        target = httpx.URL(target_url)
        inside = metering.inside(_LITELLM_BASE, target) or ""
        key = metering.key_in(fwd_headers)
        choice = await input_rules.choose(inside, "model" in target.params, incoming, body, key)
    if choice is None:
        return await _send(request, target_url, fwd_headers, body)
    fwd_headers.pop("content-length", None)  # another name has another length
    too_long = None
    for model in choice.models:
        response = await _send(request, target_url, dict(fwd_headers), choice.body(model))
        if too_long and response.status_code in (401, 403):
            # They may not use this one. What they can act on is what the model before it said.
            model, response = too_long
            break
        if not _is_too_long(response):
            break
        too_long = model, response
    if choice.counted and (isinstance(response, metering.TurnedAway) or response.status_code in _REFUSED):
        input_rules.pause(key)
    response.headers[_MODEL_HEADER] = quote(model, safe=_PLAIN)
    response.headers[_LENGTH_HEADER] = f"{choice.tokens}; by={'server' if choice.counted else 'estimate'}"
    return response


def _is_too_long(response: Response) -> bool:
    """LiteLLM says so before a stream starts, so this is never one."""
    return response.status_code == 400 and _TOO_LONG in getattr(response, "body", b"")


async def _send(request: Request, target_url: str, fwd_headers: dict[str, str], body: bytes) -> Response:
    """Send a request to LiteLLM, once it is counted."""
    # ── Rate limits and budgets ──────────────────────────────────
    # Off without a Redis address. Counts the request under the final key.
    meter: metering.Meter | None = None
    if rate_limit.is_enabled() and request.method == "POST":
        admitted = await metering.admit(request, _LITELLM_BASE, httpx.URL(target_url), fwd_headers, body)
        if isinstance(admitted, Response):
            return admitted
        meter, body = admitted

    if meter is None:
        return await _forward(request, target_url, fwd_headers, body, None)
    response = None
    try:
        response = await _forward(request, target_url, fwd_headers, body, meter)
        return response
    finally:
        # However it ended, also in a way nobody thought of. Only a stream goes on, and closes the meter itself.
        if not isinstance(response, _Metered):
            meter.close()


async def _forward(
    request: Request, target_url: str, fwd_headers: dict[str, str], body: bytes, meter: metering.Meter | None
) -> Response:
    # ── Upstream request (always stream so we can inspect headers) ─
    client = httpx.AsyncClient(timeout=_TIMEOUT, verify=settings.ssl_context)
    try:
        upstream = await client.send(
            client.build_request(
                method=request.method,
                url=target_url,
                headers=fwd_headers,
                content=body,
            ),
            stream=True,
        )
    except httpx.ConnectError:
        await client.aclose()
        if meter:
            await meter.settle()
        return Response(
            content=b'{"error":{"message":"LiteLLM proxy is unreachable","type":"proxy_error"}}',
            status_code=502,
            media_type="application/json",
        )
    except httpx.TimeoutException:
        await client.aclose()
        if meter:
            await meter.settle()
        return Response(
            content=b'{"error":{"message":"LiteLLM proxy timed out","type":"proxy_error"}}',
            status_code=504,
            media_type="application/json",
        )
    except httpx.TransportError:
        await client.aclose()
        if meter:
            await meter.settle()
        raise

    resp_headers = _response_headers(upstream.headers)
    content_type = upstream.headers.get("content-type", "")

    # ── SSE streaming response ───────────────────────────────────
    if "text/event-stream" in content_type:

        async def _close() -> None:
            await upstream.aclose()
            await client.aclose()

        async def _relay() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:
                await _close()

        answer = {"status_code": upstream.status_code, "headers": resp_headers, "media_type": "text/event-stream"}
        return _Metered(meter, upstream, _close, **answer) if meter else StreamingResponse(_relay(), **answer)

    # ── Regular (non-streaming) response ─────────────────────────
    try:
        content = await upstream.aread()
    except httpx.TransportError:
        if meter:
            await meter.settle()
        raise
    finally:
        await upstream.aclose()
        await client.aclose()
    if meter:
        if upstream.is_success:
            await meter.settle(content, upstream.headers)
        else:
            await meter.settle()

    return Response(
        content=content,
        status_code=upstream.status_code,
        headers=resp_headers,
        media_type=content_type or "application/json",
    )
