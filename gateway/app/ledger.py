"""Hands what was spent from Redis to the portal database, once a minute.

Costs gather in one list for each part of ``app.shards``. Each has its turn once a minute, and
whichever gateway comes first takes it: the list gets a unique number for a name, so nobody else
can take it, and new costs start a new list. The portal adds a number once. A gateway that got no
answer, or that died, leaves the list to be sent again under the same number.
"""

import asyncio
import json
import logging
import time
from uuid import uuid4

import httpx
from redis.exceptions import RedisError

from app import limit_rules
from app.shards import PARTS, Script, reason, run_one
from app.spend import LIST

logger = logging.getLogger(__name__)

_TURN = 60 / PARTS  # seconds between two lists, so that the database has the same to do all the time
_TAKE_OVER = 30  # seconds after which another gateway goes on with a list
_ONE_TURN = 50  # seconds a list is left alone. Less than a minute, because clocks differ
_ROWS_AT_ONCE = 5000  # A list on its way must keep its pieces: another size would be other numbers to the portal
_FIELDS_AT_ONCE = 1000

_TIMEOUT = httpx.Timeout(30.0, connect=1.0)

_CLAIMED = "claimed"  # the numbers of the lists on their way, by the time somebody took them. Each list is beside it

# KEYS: the lists on their way, the open list, and the mark that it had its turn.
# ARGV: a new number, and the two times above. Returns the number of a list to send.
# While the portal is away the open list only adds up, but every taken one would stay. So one waits at most.
_CLAIM = """
local now = tonumber(redis.call('TIME')[1])
local late = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', now - tonumber(ARGV[2]), 'LIMIT', 0, 1)[1]
if not late then
  if redis.call('ZCARD', KEYS[1]) > 0 or redis.call('EXISTS', KEYS[2]) == 0
    or not redis.call('SET', KEYS[3], 1, 'NX', 'EX', ARGV[3]) then return false end
  redis.call('RENAME', KEYS[2], KEYS[1] .. ':' .. ARGV[1])
end
redis.call('ZADD', KEYS[1], now, late or ARGV[1])
return late or ARGV[1]
"""

# KEYS: a list on its way. ARGV: where to go on. Returns how long it is, where to go on next, and some of it.
_READ = f"""
local found = redis.call('HSCAN', KEYS[1], ARGV[1], 'COUNT', {_FIELDS_AT_ONCE})
return {{redis.call('HLEN', KEYS[1]), found[1], found[2]}}
"""

# KEYS: the lists on their way, and one that arrived. ARGV: its number.
_ARRIVED = """
redis.call('UNLINK', KEYS[2])
redis.call('ZREM', KEYS[1], ARGV[1])
"""


async def hand_over(part: int) -> None:
    """Send the list of this part that somebody left behind, then the open one if it has not had its turn."""
    while True:
        args = [uuid4().hex, _TAKE_OVER, _ONE_TURN]
        if not (number := await run_one(Script(part, _CLAIM, [_CLAIMED, LIST, "turn"], args))):
            return
        rows = await _read(part, number)
        for i in range(0, len(rows), _ROWS_AT_ONCE):
            batch = {"id": f"{number}-{i // _ROWS_AT_ONCE}", "rows": rows[i : i + _ROWS_AT_ONCE]}
            added = await limit_rules.ask_backend(
                "POST", "spend", lambda answer: [answer["added"]], json=batch, timeout=_TIMEOUT, apart=True
            )
            if added is None:
                return
        await run_one(Script(part, _ARRIVED, [_CLAIMED, f"{_CLAIMED}:{number}"], [number]))


async def _read(part: int, number: str) -> list[list]:
    """The rows of a list, always in the same order."""
    found, cursor = {}, "0"
    while True:
        length, cursor, some = await run_one(Script(part, _READ, [f"{_CLAIMED}:{number}"], [cursor]))
        found |= zip(some[::2], some[1::2], strict=True)
        if cursor != "0":
            continue
        if len(found) == length:
            return [[*json.loads(field), *map(int, numbers.split())] for field, numbers in sorted(found.items())]
        found = {}  # A replica took over meanwhile. It goes through the list in another order, so this was not all


async def run() -> None:
    """Give every list its turn, for as long as the gateway runs. All gateways go by the clock."""
    turn = int(time.time() / _TURN)
    while True:
        try:
            await hand_over(turn % PARTS)
        except (RedisError, OSError) as e:
            logger.warning("Redis does not give out what was spent, trying again: %s", reason(e))
        except Exception:
            logger.exception("Could not hand over what was spent, trying again")
        # A slow gateway is late with a list rather than leaving it out, up to one round.
        turn = max(turn + 1, int(time.time() / _TURN) - PARTS + 1)
        await asyncio.sleep(max(0.0, turn * _TURN - time.time()))
