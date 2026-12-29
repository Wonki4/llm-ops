"""What the tests of the limits and budgets share: a played backend, and starting without anything remembered."""

import asyncio
import json
import time

import httpx

from app import holds, limit_rules, rate_limit, shards, spend
from app.main import app

RealAsyncClient = httpx.AsyncClient
USAGE = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
CHAT = {"model": "A", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 50}


def rule(scope, rpm=None, tpm=None, model="A", team_id="", user_id="", key_hash=""):
    """A rule as the backend sends it."""
    subject = {"team_id": team_id, "user_id": user_id, "key_hash": key_hash}
    return {"model": model, "scope": scope, "rpm": rpm, "tpm": tpm} | subject


def budget(scope, nanos, model="A", team_id="", user_id="", key_hash="", cycle="1mo", outside=None):
    """A budget as the backend sends it. One from before models could be outside the total says nothing of that."""
    subject = {"team_id": team_id, "user_id": user_id, "key_hash": key_hash}
    mark = {} if outside is None else {"outside_total": outside}
    return {"model": model, "scope": scope, "nanos": nanos, "cycle": cycle} | subject | mark


MONTH = "1mo@2026-12-01T00"
FOREVER = 4_000_000_000  # as long as the tests run


class PlayedBackend:
    """Answers what the gateway asks the portal backend. Every key belongs to HONG unless ``owners`` says otherwise."""

    def __init__(self, *rules):
        self.rules = list(rules)
        self.names = {"models": ["A", "B"], "by_deployment_id": {}, "by_target": {}}
        self.budgets: list[dict] = []
        self.prices: dict[str, list[float]] | None = {}
        # By cycle: the id of each window, when it starts and ends, and how the end is said.
        self.windows: dict[str, list[list]] | None = {
            "1mo": [[MONTH, 0, FOREVER, "2027-01-01"]],
            "1d": [["1d@2026-12-23T00", 0, FOREVER, "2026-12-24"]],
            "6h": [["6h@2026-12-23T12", 0, FOREVER, "2026-12-23T18:00:00+09:00"]],
        }
        self.owners: dict[str, list | None] = {}  # user, team, and what the person was given
        self.input_rules: dict[str, dict] | None = {}  # None is a backend from before them
        # By model: the groups with a budget, the largest first. None is a backend from before that.
        self.budget_groups: dict[str, list[str]] | None = None
        self.groups: list[str] = []  # all of them in one order, for a gateway from before that
        self.totals: dict[tuple[str, ...], int] = {}  # by scope, team, user, key and model, or with the window first
        self.knows_left_out = True  # a backend from before that says 0 for a total without some models
        self.asked_totals: list[list[tuple[str, ...]]] = []
        self.asked_windows: list[set[str]] = []
        self.written: dict[str, list[list]] = {}  # rows by batch number
        self.asked_to_write = 0
        self.status = 200
        self.failing: set[str] = set()  # paths that answer 500
        self.hangs = False
        self.takes = 0.0  # seconds for an answer, with the fixture ``backend``
        self.asked_rules = 0
        self.asked_owners: list[list[str]] = []

    @property
    def asked(self) -> int:
        return self.asked_rules + len(self.asked_owners)

    def answer(self, request: httpx.Request) -> httpx.Response | None:
        """None for a request that is not for the backend."""
        if request.url.host != "backend":
            return None
        assert request.headers["x-api-key"] == "shared"
        answer = {}
        path = request.url.path.removeprefix("/api/external/")
        if path in self.failing:
            return httpx.Response(500)
        if (request.method, request.url.path) == ("GET", "/api/external/rate-limits"):
            self.asked_rules += 1
            answer = {"rules": self.rules, "names": self.names, "groups": self.groups}
            if self.input_rules is not None:
                answer["input_rules"] = self.input_rules
            if self.budget_groups is not None:
                answer["budget_groups"] = self.budget_groups
            if self.windows is not None:  # otherwise a backend from before the budgets
                answer |= {"budgets": self.budgets, "prices": self.prices, "windows": self.windows}
        elif (request.method, request.url.path) == ("POST", "/api/external/key-owners"):
            asked = json.loads(request.content)["key_hashes"]
            self.asked_owners.append(asked)
            owners = {h: self.owners.get(h, ["HONG", ""]) for h in asked}
            answer = {"owners": {h: owner for h, owner in owners.items() if owner}}
        elif (request.method, path) == ("POST", "spend-totals"):
            asked = json.loads(request.content)
            fields = ("scope", "team_id", "user_id", "key_hash", "model")
            totals = [tuple(t[f] for f in fields) for t in asked["totals"]]
            windows = [t["window"] for t in asked["totals"]]
            self.asked_totals.append(totals)
            self.asked_windows.append(set(windows))
            nanos = [self.totals.get((w, *t), self.totals.get(t, 0)) for w, t in zip(windows, totals)]
            if self.knows_left_out:
                answer = {"nanos": nanos, "knows_left_out": True}
            else:
                answer = {"nanos": [0 if t[-1].startswith("*[") else n for n, t in zip(nanos, totals)]}
        elif (request.method, path) == ("POST", "spend"):
            batch = json.loads(request.content)
            self.asked_to_write += 1
            answer = {"added": batch["id"] not in self.written}
            self.written.setdefault(batch["id"], batch["rows"])
        if self.hangs:
            raise httpx.ReadTimeout("no answer")
        return httpx.Response(self.status, json=answer)


def forget() -> None:
    shards.forget()
    limit_rules.forget()
    rate_limit.forget()
    spend.forget()
    holds.forget()


class Upstreams:
    """Plays the backend, which knows the rules, and LiteLLM."""

    def __init__(self):
        self.backend = PlayedBackend(rule("user", 2))
        self.sent: list[httpx.Request] = []
        self.answer = lambda request: httpx.Response(200, json={"choices": [], "usage": USAGE})

    def handler(self, request: httpx.Request) -> httpx.Response:
        if answer := self.backend.answer(request):
            return answer
        self.sent.append(request)
        return self.answer(request)

    def limit_tokens(self, tpm):
        self.backend.rules = [rule("user", tpm=tpm)]


async def call(path="/v1/chat/completions", body=CHAT, headers=None, **more):
    async with RealAsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway") as client:
        more = more or {"json": body}
        return await client.post(path, headers=headers or {"Authorization": "Bearer sk-hong"}, **more)


# ─── Streams ──────────────────────────────────────────────────

HELLO = {"choices": [{"index": 0, "delta": {"content": "hi"}}]}
DONE = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
LAST = {"choices": [{"index": 0, "delta": {}}], "usage": USAGE}


def events(*payloads):
    return "".join(f"data: {p if isinstance(p, str) else json.dumps(p)}\n\n" for p in payloads).encode()


class Stream(httpx.AsyncByteStream):
    """Events, and seconds to wait between them."""

    def __init__(self, *steps):
        self.steps = steps
        self.closed = False

    async def __aiter__(self):
        for step in self.steps:
            if isinstance(step, float):
                await asyncio.sleep(step)
            elif isinstance(step, Exception):
                raise step
            else:
                yield events(step)

    async def aclose(self):
        self.closed = True


def streaming(*steps):
    stream = Stream(*steps)
    headers = {"content-type": "text/event-stream", "x-litellm-model-id": "a1"}
    return stream, lambda request: httpx.Response(200, stream=stream, headers=headers)


async def leave(until, body=CHAT | {"stream": True}, path="/v1/chat/completions", stuck=False):
    """Call, and hang up once ``until`` arrived so often. Returns what came, and how long the end took.

    ``stuck``: the client stops reading before it goes, so the gateway is sending and not reading.
    """
    what, times = until
    asked, gone, came, left_at = False, asyncio.Event(), b"", 0.0

    async def receive():
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal came, left_at
        came += message.get("body", b"")
        if came.count(what) >= times:
            left_at = left_at or time.perf_counter()
            gone.set()
            if stuck:
                await asyncio.sleep(60)

    scope = {"type": "http", "asgi": {"spec_version": "2.3"}, "http_version": "1.1", "method": "POST"}
    scope |= {"scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b""}
    await app(scope | {"headers": [(b"authorization", b"Bearer sk-hong")]}, receive, send)
    return came, time.perf_counter() - left_at
