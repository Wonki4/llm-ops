"""Budget/usage self-service MCP server (streamable HTTP, MCP SDK 2.0).

Serve with: ``uvicorn app.main:app --host 0.0.0.0 --port 8000`` (MCP endpoint at
``/mcp``, health at ``/health``).

The caller authenticates by sending their portal LiteLLM key as an HTTP bearer
token (``Authorization: Bearer <key>``). The portal issues the key with the
``sk-`` prefix stripped, so it is the bare JWT; identity_from_key accepts it
with or without ``sk-``. We decode it locally to the caller's ``user_id`` and
answer only for that user.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy.exc import StatementError
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import settings
from app.db import async_session_factory, litellm_session_factory
from app.identity import Identity, identity_from_key, key_facts
from app.tools import NotVisibleError, list_my_teams_logic, team_budget_usage_logic

logger = logging.getLogger(__name__)

mcp = MCPServer("budget-usage")

_SEND_KEY = "send your portal key as 'Authorization: Bearer <key>'"


def _authorization(ctx: Context) -> str:
    """The ``Authorization`` header of the request (Context.headers, MCP SDK 2.0)."""
    headers = getattr(ctx, "headers", None)
    try:
        return (headers.get("authorization", "") if headers is not None else "") or ""
    except Exception:  # noqa: BLE001 — never let a header-shape change 500 the tool
        return ""


def _log_refusal(tool: str, user: str, kind: str, detail: str) -> None:
    logger.warning("budget-mcp call failed: tool=%s user=%s kind=%s %s", tool, user, kind, detail)


def _authenticate(tool: str, ctx: Context) -> Identity:
    """The caller's identity. A refusal is a ``ToolError``: the SDK shows only that kind of message to
    the caller; anything else reaches them as a bare "Error executing tool". The log gets what the
    caller sent in place of a good key, by its shape only."""
    scheme, _, token = _authorization(ctx).strip().partition(" ")
    is_bearer = scheme.lower() == "bearer"
    token = token.strip() if is_bearer else ""
    if not token:
        # Never the header itself: a key sent without "Bearer" sits where the scheme should be.
        sent = "empty-bearer" if is_bearer else "not-bearer" if scheme else "absent"
        _log_refusal(tool, "-", "unauthenticated", f"reason='no bearer token' authorization={sent}")
        raise ToolError(f"unauthenticated: {_SEND_KEY}")
    try:
        return identity_from_key(token, settings.key_jwt_secret)
    except ValueError as e:
        _log_refusal(tool, "-", "unauthenticated", f"reason={str(e)!r} {key_facts(token)}")
        raise ToolError(f"unauthenticated: {e}; {_SEND_KEY}") from e


def _hide_query_parameters(error: BaseException | None) -> None:
    """Keep query parameters (the caller's ids, a tool's arguments) out of the traceback of ``error``,
    which also prints the errors that led to it."""
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, StatementError):
            error.hide_parameters = True
        error = error.__cause__ or error.__context__


@contextmanager
def _caller(tool: str, ctx: Context) -> Iterator[Identity]:
    """The caller of ``tool``, for the length of the call.

    A call that fails leaves one line in the log saying which tool, who called and why. This server
    writes it because the SDK logs a failed call only from 2.3 on and never says who called. The log
    format is the bare message, so the line names the server too.
    """
    ident = _authenticate(tool, ctx)
    try:
        yield ident
    except NotVisibleError as e:
        _log_refusal(tool, ident.user_id, "refused", f"reason={str(e)!r}")
        raise ToolError(str(e)) from e
    except Exception as e:
        _hide_query_parameters(e)
        logger.exception(
            "budget-mcp call failed: tool=%s user=%s kind=unexpected error=%s", tool, ident.user_id, type(e).__name__
        )
        raise


@mcp.tool()
async def list_my_teams(ctx: Context) -> dict:
    """List the teams you belong to and are allowed to see.

    Returns {"teams": [{"team_id", "team_alias"}]}. Pass a team_id to
    get_team_budget_usage.
    """
    with _caller("list_my_teams", ctx) as ident:
        async with async_session_factory() as portal, litellm_session_factory() as litellm:
            return await list_my_teams_logic(portal, litellm, ident.user_id)


@mcp.tool()
async def get_team_budget_usage(team_id: str, ctx: Context) -> dict:
    """Your OWN budget and spend within `team_id`.

    Returns max_budget, spend, remaining, budget_duration, reset_at (some may be
    null when unlimited / no reset). Errors if you are not a member of that team.
    """
    with _caller("get_team_budget_usage", ctx) as ident:
        async with async_session_factory() as portal, litellm_session_factory() as litellm:
            return await team_budget_usage_logic(portal, litellm, ident.user_id, team_id)


async def _health(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


class _FreshStreamOnResume:
    """Give a client that asks to resume its event stream a new stream.

    This server keeps no event history, so it has nothing to replay. The SDK returns without answering
    a ``GET`` that carries ``Last-Event-ID`` in that case, and the HTTP server turns that into a 500.
    Without the header the same request opens a stream as usual.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] == "GET":
            scope = {**scope, "headers": [header for header in scope["headers"] if header[0] != b"last-event-id"]}
        await self.app(scope, receive, send)


# Top-level ASGI app (served directly, so its built-in lifespan runs the
# streamable-HTTP session manager). DNS-rebinding host protection is disabled:
# this is an internal service authenticated by the sk- key, not a
# browser-localhost target, and it is reached via the in-cluster service name.
app = mcp.streamable_http_app(
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)
app.router.routes.append(Route("/health", _health, methods=["GET"]))
app.add_middleware(_FreshStreamOnResume)
