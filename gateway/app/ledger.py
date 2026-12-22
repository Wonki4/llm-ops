"""Hands what was spent from Redis to the portal database, once a minute.

Costs gather in 64 lists. Each has its turn once a minute, and whichever gateway comes first
takes it: the list gets a unique number for a name, so nobody else can take it, and new costs
start a new list. The portal adds a number once. A gateway that got no answer, or that died,
leaves the list to be sent again under the same number.
"""

import asyncio
import json
import logging
import time
from uuid import uuid4

import httpx
from redis.exceptions import RedisError

from app import limit_rules, rate_limit
from app.spend import PARTS, list_key

logger = logging.getLogger(__name__)

_TURN = 60 / PARTS  # seconds between two lists, so that the database has the same to do all the time
_TAKE_OVER = 30  # seconds after which another gateway goes on with a list
_ONE_TURN = 50  # seconds a list is left alone. Less than a minute, because clocks differ
_MOST_WAITING = 64  # while the portal is away open lists only add up, but every taken one would stay

_TIMEOUT = httpx.Timeout(30.0, connect=1.0)

_CLAIMED = "gwspend:claimed"  # the lists on their way, by the time somebody took them

# KEYS: the lists on their way, the list whose turn it is, and the mark that it had its turn.
# ARGV: a new name, and the three numbers above. Returns the name of a list and what is in it.
_CLAIM = """
local now = tonumber(redis.call('TIME')[1])
local late = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', now - tonumber(ARGV[2]), 'LIMIT', 0, 1)[1]
local name = late or ARGV[1]
if not late then
  if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[4]) or redis.call('EXISTS', KEYS[2]) == 0
    or not redis.call('SET', KEYS[3], 1, 'NX', 'EX', ARGV[3]) then return false end
  redis.call('RENAME', KEYS[2], name)
end
redis.call('ZADD', KEYS[1], now, name)
return {name, redis.call('HGETALL', name)}
"""

# KEYS: the lists on their way, and one that arrived.
_ARRIVED = """
redis.call('DEL', KEYS[2])
redis.call('ZREM', KEYS[1], KEYS[2])
"""


async def hand_over(part: int) -> None:
    """Send every list that somebody else left behind, then this one if it has not had its turn."""
    while True:
        keys = [_CLAIMED, list_key(part), f"gwspend:turn:{part}"]
        args = [f"{_CLAIMED}:{uuid4().hex}", _TAKE_OVER, _ONE_TURN, _MOST_WAITING]
        [claimed] = await rate_limit.run([(_CLAIM, keys, args)])
        if not claimed:
            return
        name, content = claimed
        rows = [
            [*json.loads(field), *map(int, numbers.split())]
            for field, numbers in zip(content[::2], content[1::2], strict=True)
        ]
        batch = {"id": name.rsplit(":", 1)[1], "rows": rows}
        added = await limit_rules.ask_backend(
            "POST", "spend", lambda answer: [answer["added"]], json=batch, timeout=_TIMEOUT, apart=True
        )
        if added is None:
            return
        await rate_limit.run([(_ARRIVED, [_CLAIMED, name], [])])


async def run() -> None:
    """Give every list its turn, for as long as the gateway runs. All gateways go by the clock."""
    turn = int(time.time() / _TURN)
    while True:
        try:
            await hand_over(turn % PARTS)
        except (RedisError, OSError) as e:
            logger.warning("Redis does not give out what was spent, trying again: %r", e)
        except Exception:
            logger.exception("Could not hand over what was spent, trying again")
        # A slow gateway is late with a list rather than leaving it out, up to one round.
        turn = max(turn + 1, int(time.time() / _TURN) - PARTS + 1)
        await asyncio.sleep(max(0.0, turn * _TURN - time.time()))
