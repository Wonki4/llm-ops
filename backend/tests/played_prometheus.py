"""A Prometheus that answers what a test puts in, by the ``kind`` that each part of a question gives its values."""

import json
import re
from collections import defaultdict
from urllib.parse import parse_qs

import httpx


def vector(rows) -> bytes:
    return json.dumps({"status": "success", "data": {"resultType": "vector", "result": rows}}).encode()


class PlayedPrometheus:
    def __init__(self):
        self.values = defaultdict(list)  # kind: [(labels, value)]
        self.asked = []  # (address, headers, question)
        self.answer = None  # instead of the values: status, headers and body
        self.before = None  # awaited before an answer

    def says(self, pod, ns="serving", **values):
        """The values of one pod, by kind."""
        for kind, value in values.items():
            self.values[kind].append(({"namespace": ns, "pod": pod}, value))

    def gpus(self, pod, value, ns="serving", kind="dev", exported=True):
        """How busy the GPUs of a pod are: each of them, or all 8 the same. An exporter is a pod of its own, and
        Prometheus sets its name first."""
        own = {"namespace": "gpu-operator", "pod": "exporter-x"}
        of = {"exported_namespace": ns, "exported_pod": pod} if exported else {"namespace": ns, "pod": pod}
        for gpu, busy in enumerate(value if isinstance(value, list) else [value] * 8):
            self.values[kind].append((own | of | {"gpu": str(gpu)}, busy))

    def forget(self):
        self.values.clear()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        query = parse_qs(request.content.decode())["query"][0]
        self.asked.append((str(request.url), dict(request.headers), query))
        if self.before:
            await self.before()
        if self.answer is not None:
            status, headers, body = self.answer
            return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body))
        rows = [
            {"metric": labels | {"kind": kind}, "value": [0, str(value)]}
            for kind in re.findall(r'"kind", "(\w+)"', query) for labels, value in self.values[kind]
        ]
        return httpx.Response(200, stream=httpx.ByteStream(vector(rows)))

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))
