"""Many callers, few round trips."""

import asyncio

import pytest

from app.batch import Batch


async def test_what_arrives_during_a_round_trip_goes_out_together():
    sent, answered = [], asyncio.Event()

    async def send(items):
        sent.append(items)
        await answered.wait()
        return [x * 10 for x in items]

    batch = Batch(send, size=3)
    first = batch.ask(1)
    await asyncio.sleep(0)
    assert sent == [[1]], "a lone caller does not wait for others"
    later = [batch.ask(x) for x in (2, 3, 4, 5)]
    answered.set()
    assert await asyncio.gather(first, *later) == [10, 20, 30, 40, 50]
    assert sent == [[1], [2, 3, 4], [5]]
    assert await batch.ask(6) == 60


async def test_a_caller_that_left_does_not_disturb_the_others():
    async def send(items):
        await asyncio.sleep(0)
        return items

    batch = Batch(send, size=10)
    left, stayed = batch.ask(1), batch.ask(2)
    left.cancel()
    assert await stayed == 2


async def test_a_failed_round_trip_is_told_to_its_callers_only():
    async def send(items):
        if 1 in items:
            raise ValueError("no")
        return items

    batch = Batch(send, size=1)
    bad, good = batch.ask(1), batch.ask(2)
    with pytest.raises(ValueError):
        await bad
    assert await good == 2


async def test_it_can_gather_for_a_while_first():
    sent = []

    async def send(items):
        sent.append(items)
        return items

    batch = Batch(send, size=10, gather=0.02)
    first = batch.ask(1)
    await asyncio.sleep(0.005)
    await asyncio.gather(first, batch.ask(2))
    assert sent == [[1, 2]]
