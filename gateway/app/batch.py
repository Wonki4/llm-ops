"""Answers many callers with few round trips."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Any


class Batch:
    """Sends together what callers ask for at the same time.

    While one round trip is under way the next batch gathers, so batches grow with the load
    and a lone caller does not wait. ``send`` gets a list and returns the answers in its order.
    ``gather`` is a pause before each round trip, for questions nobody waits for.
    """

    def __init__(self, send: Callable[[list], Awaitable[Sequence]], size: int, gather: float | None = None):
        self._send = send
        self._size = size
        self._gather = gather
        self._waiting: list[tuple[Any, asyncio.Future]] = []
        self._sending: asyncio.Task | None = None

    def ask(self, item: Any) -> asyncio.Future:
        answer = asyncio.get_running_loop().create_future()
        self._waiting.append((item, answer))
        if self._sending is None:
            self._sending = asyncio.create_task(self._send_all())
        return answer

    async def _send_all(self) -> None:
        try:
            while self._waiting:
                if self._gather is not None:
                    await asyncio.sleep(self._gather)
                batch, self._waiting = self._waiting[: self._size], self._waiting[self._size :]
                try:
                    answers = await self._send([item for item, _ in batch])
                except Exception as e:
                    for _, waiting in batch:
                        if not waiting.done():
                            waiting.set_exception(e)
                    continue
                for (_, waiting), answer in zip(batch, answers, strict=True):
                    if not waiting.done():  # its caller may have left
                        waiting.set_result(answer)
        finally:
            self._sending = None
