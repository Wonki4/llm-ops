"""What the tests of the rate limits share: a played backend, and starting without anything remembered."""

import json

import httpx

from app import limit_rules, rate_limit


def rule(scope, rpm=None, tpm=None, model="A", team_id="", user_id="", key_hash=""):
    """A rule as the backend sends it."""
    subject = {"team_id": team_id, "user_id": user_id, "key_hash": key_hash}
    return {"model": model, "scope": scope, "rpm": rpm, "tpm": tpm} | subject


class PlayedBackend:
    """Answers what the gateway asks the portal backend. Every key belongs to HONG unless ``owners`` says otherwise."""

    def __init__(self, *rules):
        self.rules = list(rules)
        self.names = {"models": ["A", "B"], "by_deployment_id": {}, "by_target": {}}
        self.owners: dict[str, list[str] | None] = {}
        self.status = 200
        self.hangs = False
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
        if (request.method, request.url.path) == ("GET", "/api/external/rate-limits"):
            self.asked_rules += 1
            answer = {"rules": self.rules, "names": self.names}
        elif (request.method, request.url.path) == ("POST", "/api/external/key-owners"):
            asked = json.loads(request.content)["key_hashes"]
            self.asked_owners.append(asked)
            owners = {h: self.owners.get(h, ["HONG", ""]) for h in asked}
            answer = {"owners": {h: owner for h, owner in owners.items() if owner}}
        if self.hangs:
            raise httpx.ReadTimeout("no answer")
        return httpx.Response(self.status, json=answer)


def forget() -> None:
    limit_rules.forget()
    rate_limit.forget()
