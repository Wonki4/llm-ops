"""What a caller sees over HTTP when a tool refuses the call."""

import base64
import json
import logging

import anyio
import pytest
from jose import jwt
from sqlalchemy.exc import DBAPIError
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


# ─── what the pod log says about a failed call ────────────────


def _key_signed_with(secret: str) -> str:
    sub = json.dumps(
        {"keyId": 10001, "prjId": "team-1", "keyType": "PRJ", "regUserId": "E12345", "iat": 1},
        separators=(",", ":"),
    )
    return jwt.encode({"sub": sub}, secret, algorithm="HS256")


@pytest.fixture
def failed_call(client, session_headers, caplog):
    """Call a tool and return the one line the server logged about its failure."""

    def call(name: str, arguments: dict, **headers: str) -> str:
        caplog.clear()
        with caplog.at_level(logging.INFO):
            response = client.post(
                "/mcp",
                headers={**session_headers, **headers},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
            )
        assert _reply(response)["result"]["isError"] is True
        lines = [record.getMessage() for record in caplog.records if record.name == "app.main"]
        assert len(lines) == 1, lines
        return lines[0]

    return call


@pytest.fixture
def tool_logic_raises(monkeypatch):
    """Make the logic behind ``get_team_budget_usage`` raise, with no database behind the tool."""

    class NoDatabase:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *_):
            return False

    def install(error: Exception) -> None:
        async def fail(*_):
            raise error

        monkeypatch.setattr(server, "async_session_factory", NoDatabase)
        monkeypatch.setattr(server, "litellm_session_factory", NoDatabase)
        monkeypatch.setattr(server, "team_budget_usage_logic", fail)

    return install


def test_a_call_without_a_key_is_logged_with_its_tool(failed_call):
    line = failed_call("list_my_teams", {})
    assert line.startswith("budget-mcp call failed: ")
    assert "tool=list_my_teams" in line
    assert "user=-" in line
    assert "kind=unauthenticated" in line
    assert "authorization=absent" in line


def test_a_key_sent_without_the_bearer_scheme_is_logged_as_such_and_not_shown(failed_call, caplog):
    key = _portal_key()
    line = failed_call("list_my_teams", {}, Authorization=key)
    assert "kind=unauthenticated" in line
    assert "authorization=not-bearer" in line
    assert key not in caplog.text


def test_an_empty_bearer_is_logged_as_such(failed_call):
    line = failed_call("list_my_teams", {}, Authorization="Bearer")
    assert "authorization=empty-bearer" in line


def test_a_refused_login_token_is_logged_by_its_shape_and_not_shown(failed_call, caplog):
    token = _login_token()
    line = failed_call("get_team_budget_usage", {"team_id": "team-1"}, Authorization=f"Bearer {token}")
    assert "tool=get_team_budget_usage" in line
    assert "user=-" in line
    assert "kind=unauthenticated" in line
    assert "not a portal key" in line
    assert "key_sk_prefix=no" in line
    assert f"key_len={len(token)}" in line
    assert "key_segments=3" in line
    assert "key_alg='RS256'" in line
    assert "key_typ='JWT'" in line
    for part in token.split("."):
        assert part not in caplog.text


def test_a_key_signed_with_another_secret_is_logged_with_the_user_it_claims(failed_call, caplog):
    key = _key_signed_with("some-other-secret")
    line = failed_call("list_my_teams", {}, Authorization=f"Bearer sk-{key}")
    assert "user=-" in line  # the claim is not verified, so it is not the caller
    assert "Signature verification failed" in line
    assert "key_sk_prefix=yes" in line
    assert f"key_len={len(key) + 3}" in line
    assert "key_alg='HS256'" in line
    assert "claimed_user='E12345'" in line
    for part in key.split("."):
        assert part not in caplog.text
    assert "some-other-secret" not in caplog.text
    assert settings.key_jwt_secret not in caplog.text


def test_a_key_that_is_not_a_jwt_is_logged_by_its_length_only(failed_call, caplog):
    line = failed_call("list_my_teams", {}, Authorization="Bearer sk-opaque1234567890")
    assert "key_sk_prefix=yes" in line
    assert "key_len=19" in line
    assert "key_segments=1" in line
    assert "key_alg" not in line
    assert "claimed_user" not in line
    assert "opaque1234567890" not in caplog.text


def test_text_in_a_key_header_is_kept_short_and_on_one_line(failed_call):
    def part(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    header = part({"alg": "none\nbudget-mcp call failed: tool=x", "typ": "t" * 5000})
    line = failed_call("list_my_teams", {}, Authorization=f"Bearer {header}.{part({})}.c2ln")
    assert "\n" not in line
    assert "t" * 100 not in line


def test_a_refused_team_is_logged_with_the_caller_and_without_the_argument(failed_call, tool_logic_raises, caplog):
    tool_logic_raises(NotVisibleError("not a member of this team, or team not visible"))
    line = failed_call(
        "get_team_budget_usage", {"team_id": "team-asked-for-77"}, Authorization=f"Bearer {_portal_key()}"
    )
    assert line.startswith("budget-mcp call failed: ")
    assert "tool=get_team_budget_usage" in line
    assert "user=E12345" in line
    assert "kind=refused" in line
    assert "reason='not a member of this team, or team not visible'" in line
    assert "team-asked-for-77" not in caplog.text
    assert _portal_key() not in caplog.text


def test_an_unexpected_error_is_logged_with_the_caller_and_its_traceback(failed_call, tool_logic_raises, caplog):
    tool_logic_raises(RuntimeError("the database went away"))
    line = failed_call("get_team_budget_usage", {"team_id": "team-1"}, Authorization=f"Bearer {_portal_key()}")
    assert "tool=get_team_budget_usage" in line
    assert "user=E12345" in line
    assert "kind=unexpected" in line
    assert "error=RuntimeError" in line
    (record,) = [record for record in caplog.records if record.name == "app.main"]
    assert record.exc_info and record.exc_info[0] is RuntimeError
    assert "the database went away" in caplog.text  # the traceback says what happened


def _database_error() -> DBAPIError:
    return DBAPIError(
        'SELECT 1 FROM "LiteLLM_TeamTable" WHERE team_id = $1',
        ("team-asked-for-77",),
        ConnectionError("connection refused"),
    )


def _error_while_handling_a_database_error() -> RuntimeError:
    try:
        try:
            raise _database_error()
        except DBAPIError:
            raise RuntimeError("could not close the session")
    except RuntimeError as error:
        return error


@pytest.mark.parametrize(
    ("error", "kind"),
    [(_database_error(), "DBAPIError"), (_error_while_handling_a_database_error(), "RuntimeError")],
    ids=["raised by the query", "behind a later error"],
)
def test_query_parameters_of_a_database_error_stay_out_of_the_log(failed_call, tool_logic_raises, caplog, error, kind):
    tool_logic_raises(error)
    line = failed_call(
        "get_team_budget_usage", {"team_id": "team-asked-for-77"}, Authorization=f"Bearer {_portal_key()}"
    )
    assert "kind=unexpected" in line
    assert f"error={kind}" in line
    assert "connection refused" in caplog.text
    assert "team-asked-for-77" not in caplog.text


def test_a_client_that_asks_to_resume_its_event_stream_gets_a_stream(client):
    # The server keeps no event history. Asking to resume used to get no answer at all, which the HTTP
    # server reports as 500; the client is given a fresh stream instead.
    session = _open_session(client)
    assert _event_stream_status(client, {**session, "Last-Event-ID": "1"}) == 200
