"""What a caller sees over HTTP when a tool refuses the call."""

import base64
import json
import logging

import anyio
import pytest
from jose import jwt
from starlette.testclient import TestClient

import app.main as server
from app.config import settings
from app.tools import NotVisibleError

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
VERSION = "2025-06-18"


def _portal_key() -> str:
    sub = json.dumps(
        {"keyId": 10001, "prjId": "team-1", "keyType": "PRJ", "regUserId": "E12345", "iat": 1},
        separators=(",", ":"),
    )
    return jwt.encode({"sub": sub}, settings.key_jwt_secret, algorithm="HS256")


def _login_token() -> str:
    """A JWT shaped like a Keycloak login (SSO) token: RS256 in the header. Never verified, so unsigned."""

    def part(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'RS256', 'typ': 'JWT', 'kid': 'k1'})}.{part({'preferred_username': 'e12345'})}.c2ln"


def _reply(response) -> dict:
    if "text/event-stream" in response.headers.get("content-type", ""):
        data = next(line[5:] for line in response.text.splitlines() if line.startswith("data:") and line[5:].strip())
        return json.loads(data)
    return response.json()


@pytest.fixture(scope="module")
def client():
    # The app's lifespan (the SDK session manager) can start once per process, so one client for the module.
    with TestClient(server.app) as test_client:
        yield test_client


def _open_session(client) -> dict:
    opened = client.post(
        "/mcp",
        headers=HEADERS,
        json={
            "jsonrpc": "2.0",
            "id": 0,
            "method": "initialize",
            "params": {"protocolVersion": VERSION, "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
        },
    )
    assert opened.status_code == 200
    headers = dict(HEADERS, **{"MCP-Protocol-Version": VERSION})
    if session_id := opened.headers.get("mcp-session-id"):
        headers["Mcp-Session-Id"] = session_id
    client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    return headers


@pytest.fixture(scope="module")
def session_headers(client):
    return _open_session(client)


def _event_stream_status(client, headers: dict) -> int | None:
    """The status the app starts its answer to ``GET /mcp`` with, or None when it returns without answering.

    An event stream has no end and the test client waits for the end of a response, so this drives the
    app directly on the client's event loop and stops listening as soon as the answer has started.
    """

    async def ask() -> int | None:
        started: list[int] = []
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "root_path": "",
            "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()],
            "server": ("testserver", 80),
            "client": ("testclient", 50000),
        }
        body_sent = False
        with anyio.CancelScope() as listening:

            async def receive() -> dict:
                # An empty request body once, then a client that stays connected.
                nonlocal body_sent
                if body_sent:
                    await anyio.sleep_forever()
                body_sent = True
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message: dict) -> None:
                if message["type"] == "http.response.start":
                    started.append(message["status"])
                    listening.cancel()

            await server.app(scope, receive, send)
        return started[0] if started else None

    return client.portal.call(ask)


def _call_tool(client, session_headers, name: str, arguments: dict, bearer: str | None = None) -> dict:
    headers = dict(session_headers)
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    response = client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
    )
    assert response.status_code == 200
    return _reply(response)["result"]


def _text(result: dict) -> str:
    return " ".join(block.get("text", "") for block in result["content"])


def test_caller_is_told_to_send_a_key_when_none_came(client, session_headers):
    result = _call_tool(client, session_headers, "list_my_teams", {})
    assert result["isError"] is True
    assert "unauthenticated" in _text(result)
    assert "Authorization: Bearer <key>" in _text(result)


def test_caller_is_told_a_login_token_is_not_a_portal_key(client, session_headers):
    result = _call_tool(client, session_headers, "list_my_teams", {}, bearer=_login_token())
    assert result["isError"] is True
    assert "not a portal key" in _text(result)
    assert "RS256" in _text(result)


def test_caller_is_told_when_the_team_is_not_theirs(client, session_headers, monkeypatch):
    class NoDatabase:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *_):
            return False

    async def not_visible(*_):
        raise NotVisibleError("not a member of this team, or team not visible")

    monkeypatch.setattr(server, "async_session_factory", NoDatabase)
    monkeypatch.setattr(server, "litellm_session_factory", NoDatabase)
    monkeypatch.setattr(server, "team_budget_usage_logic", not_visible)

    result = _call_tool(client, session_headers, "get_team_budget_usage", {"team_id": "other"}, bearer=_portal_key())
    assert result["isError"] is True
    assert "not a member of this team, or team not visible" in _text(result)


def test_a_refused_key_is_not_logged_as_a_crash(client, session_headers, caplog):
    with caplog.at_level(logging.INFO):
        _call_tool(client, session_headers, "list_my_teams", {}, bearer=_login_token())
    assert not [record for record in caplog.records if record.exc_info]
    assert any("not a portal key" in record.getMessage() for record in caplog.records)


def test_a_client_that_asks_to_resume_its_event_stream_gets_a_stream(client):
    # The server keeps no event history. Asking to resume used to get no answer at all, which the HTTP
    # server reports as 500; the client is given a fresh stream instead.
    session = _open_session(client)
    assert _event_stream_status(client, {**session, "Last-Event-ID": "1"}) == 200
