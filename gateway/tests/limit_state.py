"""What the tests of the limits and budgets share: a played backend, and starting without anything remembered."""

import json

import httpx

from app import limit_rules, rate_limit, spend
from app.main import app

RealAsyncClient = httpx.AsyncClient
USAGE = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
CHAT = {"model": "A", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 50}


def rule(scope, rpm=None, tpm=None, model="A", team_id="", user_id="", key_hash=""):
    """A rule as the backend sends it."""
    subject = {"team_id": team_id, "user_id": user_id, "key_hash": key_hash}
    return {"model": model, "scope": scope, "rpm": rpm, "tpm": tpm} | subject


def budget(scope, nanos, model="A", team_id="", user_id="", key_hash=""):
    """A budget as the backend sends it."""
    subject = {"team_id": team_id, "user_id": user_id, "key_hash": key_hash}
    return {"model": model, "scope": scope, "nanos": nanos} | subject


class PlayedBackend:
    """Answers what the gateway asks the portal backend. Every key belongs to HONG unless ``owners`` says otherwise."""

    def __init__(self, *rules):
        self.rules = list(rules)
        self.names = {"models": ["A", "B"], "by_deployment_id": {}, "by_target": {}}
        self.budgets: list[dict] = []
        self.prices: dict[str, list[float]] | None = {}
        self.months = [["2026-12", 4_000_000_000]]  # goes on for as long as the tests run
        self.owners: dict[str, list[str] | None] = {}
        self.totals: dict[tuple[str, ...], int] = {}  # by scope, team, user, key and model
        self.asked_totals: list[list[tuple[str, ...]]] = []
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
            answer = {"rules": self.rules, "names": self.names}
            answer |= {"budgets": self.budgets, "prices": self.prices, "months": self.months}
        elif (request.method, request.url.path) == ("POST", "/api/external/key-owners"):
            asked = json.loads(request.content)["key_hashes"]
            self.asked_owners.append(asked)
            owners = {h: self.owners.get(h, ["HONG", ""]) for h in asked}
            answer = {"owners": {h: owner for h, owner in owners.items() if owner}}
        elif (request.method, path) == ("POST", "spend-totals"):
            asked = json.loads(request.content)
            fields = ("scope", "team_id", "user_id", "key_hash", "model")
            totals = [tuple(t[f] for f in fields) for t in asked["totals"]]
            self.asked_totals.append(totals)
            answer = {"nanos": [self.totals.get(t, 0) for t in totals]}
        elif (request.method, path) == ("POST", "spend"):
            batch = json.loads(request.content)
            self.asked_to_write += 1
            answer = {"added": batch["id"] not in self.written}
            self.written.setdefault(batch["id"], batch["rows"])
        if self.hangs:
            raise httpx.ReadTimeout("no answer")
        return httpx.Response(self.status, json=answer)


def forget() -> None:
    limit_rules.forget()
    rate_limit.forget()
    spend.forget()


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
LAST = {"choices": [{"index": 0, "delta": {}}], "usage": USAGE}


def events(*payloads):
    return "".join(f"data: {p if isinstance(p, str) else json.dumps(p)}\n\n" for p in payloads).encode()
