"""Where the gateway's values are in Redis, be it a single server or a cluster.

A cluster divides its keys into slots and gives every shard, a master with its replicas, some of
them. A script may only use keys of one slot. Everything a call is held against belongs to one team
or to one person, so teams and people are divided into 64 parts, and all of a part is in one slot.
A single Redis has all parts.

Scripts go to the master of a shard. When it fails, a replica takes its place. The gateway learns of
that, and of slots that moved, by asking the cluster again.
"""

import asyncio
import hashlib
import re
from binascii import crc32
from collections import defaultdict
from collections.abc import Awaitable, Iterator
from contextlib import suppress
from functools import cache
from itertools import chain, count
from time import monotonic
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.crc import key_slot
from redis.exceptions import (
    ClusterDownError,
    MovedError,
    NoScriptError,
    ReadOnlyError,
    RedisError,
    ResponseError,
)
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.batch import Batch
from app.config import settings

PARTS = 64
_SLOTS = 16384

_PAUSE = 1.0  # seconds a shard is left alone after it did not answer, so that an outage slows nobody down

# What comes from a shard that has no master at the moment. The cluster may know of a new one.
_AWAY = (RedisConnectionError, RedisTimeoutError, ClusterDownError, ReadOnlyError, OSError)


class Script(NamedTuple):
    """A script for the values of one part. ``keys`` are without the tag that brings them there."""

    part: int
    lua: str
    keys: list[str]
    args: list


# ─── Names ────────────────────────────────────────────────────


def _tag(part: int) -> str:
    """A cluster looks only at what is in braces. The number behind the part leads to a slot in the
    part's share of them all, so that every shard gets as many parts as the next one."""
    return next(tag for i in count() if key_slot((tag := f"{{gw{part}-{i}}}").encode()) * PARTS // _SLOTS == part)


_TAGS = [_tag(part) for part in range(PARTS)]
_PART_OF = {tag: part for part, tag in enumerate(_TAGS)}
_SLOT_OF = [key_slot(tag.encode()) for tag in _TAGS]
ANY_PART = "{gw*}"  # for a search


def part_of(who: str) -> int:
    """The part a team or a person is in."""
    return crc32(who.encode()) % PARTS


def name(part: int, key: str) -> str:
    """What Redis calls a key."""
    return _TAGS[part] + key


def split(name: str) -> tuple[int, str]:
    """The part and the key of a name."""
    end = name.index("}") + 1
    return _PART_OF[name[:end]], name[end:]


# ─── Shards ───────────────────────────────────────────────────


@cache
def _sha(lua: str) -> str:
    return hashlib.sha1(lua.encode()).hexdigest()


class _Shard:
    """The master of a shard. Without an address, the one Redis we were told about."""

    def __init__(self, address: tuple[str, int] | None = None):
        self.address = address
        self._error: Exception | None = None  # why it did not answer, until ``_back_at``
        self._back_at = 0.0
        self.is_cut_off = False  # it hears nothing from the other masters. A replica may have its slots by now
        self._loaded: set[str] = set()
        self.redis = Redis.from_url(
            _url_of(address),
            socket_connect_timeout=0.5,
            socket_timeout=1,
            decode_responses=True,
            # A pooled connection may be dead after Redis restarted. Scripts that timed
            # out may have run, so those are not tried again.
            retry=Retry(NoBackoff(), 1, supported_errors=(RedisConnectionError,)),
        )

    @property
    def is_away(self) -> bool:
        return monotonic() < self._back_at

    def leave_alone(self, error: Exception) -> None:
        self._error, self._back_at = error, monotonic() + _PAUSE

    async def evaluate(self, calls: list[Script]) -> list:
        """The answers of the scripts. One that failed has its error for an answer."""
        if self.is_away:
            return [self._error] * len(calls)
        try:
            answers = await self._evaluate(calls)
            lost = [i for i, answer in enumerate(answers) if isinstance(answer, NoScriptError)]
            if lost:  # Redis restarted
                self._loaded.clear()
                for i, answer in zip(lost, await self._evaluate([calls[i] for i in lost]), strict=True):
                    answers[i] = answer
        except (RedisError, OSError) as e:
            self.leave_alone(e)
            _look_soon()
            return [e] * len(calls)
        self.is_cut_off = any(isinstance(answer, ClusterDownError) for answer in answers)
        if any(isinstance(answer, ReadOnlyError) for answer in answers):
            await self.hang_up()  # the address may lead to another server by now
        if any(isinstance(answer, _AWAY) for answer in answers):
            _look_soon()
        return answers

    async def _evaluate(self, calls: list[Script]) -> list:
        for lua in {call.lua for call in calls} - self._loaded:
            await self.redis.script_load(lua)
            self._loaded.add(lua)
        pipe = self.redis.pipeline(transaction=False)
        for part, lua, keys, args in calls:
            tag = _TAGS[part]
            pipe.evalsha(_sha(lua), len(keys), *[tag + key for key in keys], *args)
        answers = await pipe.execute(raise_on_error=False)
        # Redis 6 wraps the error of a command into one of the script.
        return [
            ReadOnlyError(str(x)) if isinstance(x, ResponseError) and "-READONLY " in str(x) else x for x in answers
        ]

    async def hang_up(self) -> None:
        """Close the connections nobody uses right now."""
        with suppress(RedisError, OSError):  # those to a server that is gone may not close in time
            await self.redis.connection_pool.disconnect(inuse_connections=False)


# What stands before the hosts, the login included, then the hosts, and what comes after them.
_URL = re.compile(r"(\w+://(?:[^/?#]*@)?)([^/?#]*)(.*)", re.DOTALL)  # a secret may end with a line break


def _addresses() -> list[tuple[str, int] | None]:
    """Where the settings say to ask for the shards. None is their one address, which may lead to a single Redis.

    Several, with commas between them, are nodes of one cluster. Any one that answers is enough.
    """
    url = _URL.fullmatch(settings.redis_url)
    if not url or "," not in url[2]:
        return [None]
    urls = [urlsplit(f"//{host.strip()}") for host in url[2].split(",") if host.strip()]
    return [(url.hostname or "", url.port or 6379) for url in urls]


def _url_of(address: tuple[str, int] | None) -> str:
    """Every node takes the user, the password and the options of the settings."""
    if address is None:
        return settings.redis_url
    before, _, after = _URL.fullmatch(settings.redis_url).groups()
    host = f"[{address[0]}]" if ":" in address[0] else address[0]
    return f"{before}{host}:{address[1]}{after}"


_shards: dict[tuple[str, int] | None, _Shard] = {}  # by address
_home: list[_Shard | None] = []  # by part. Empty until somebody asked
_unknown: Exception | None = None  # why no part has a shard
_looking: asyncio.Task | None = None
_look_at = 0.0


def _look_soon() -> None:
    """Look for a new master beside the requests, once a second at most."""
    global _look_at
    if monotonic() >= _look_at:
        _look_at = monotonic() + _PAUSE
        _look_again()


async def _look(first: _Shard | None = None) -> Exception | None:
    """Learn which shard has which part, or why that is impossible. Everybody waits for the same answer."""
    return await asyncio.shield(_look_again(first))


def _look_again(first: _Shard | None = None) -> asyncio.Task:
    global _looking
    if _looking is None or _looking.done():
        _looking = asyncio.create_task(_find_shards(first))
    return _looking


async def _find_shards(first: _Shard | None = None) -> Exception | None:
    """Ask ``first``, then the other shards, and at last the addresses in the settings."""
    error: Exception | None = None
    seeds: list[_Shard] = []
    incomplete: list[_Shard | None] = []
    known = sorted(_shards.values(), key=lambda x: (x is not first, x.is_away, x.is_cut_off))
    try:
        seeds += [_Shard(address) for address in _addresses() if address not in _shards]
    except ValueError:  # its words may hold a piece of the password
        error = ValueError("APP_REDIS_URL cannot be read. Percent-encode special characters in the password")
    for answer in chain(map(_slots_of, known), _all_at_once(seeds)):
        shard, slots = await answer
        if isinstance(slots, Exception):
            # A node of a cluster may refuse as well. So only the one address in the settings can lead to a single
            # Redis. Of several, each gateway might take another one, and count for itself.
            refused = isinstance(slots, ResponseError) and not isinstance(slots, _AWAY)
            if refused and shard.address is None:
                await _settle_in([shard] * PARTS)
                return None
            if refused or error is None:  # what one says tells more than that another is not there
                error = slots
            continue
        homes = _homes(slots, shard)
        if all(homes):
            await _settle_in(homes)
            return None
        if not any(incomplete):
            incomplete = homes  # a node that has just started knows little, or a shard is lost
    if any(incomplete):
        await _settle_in(incomplete)
        return None
    error = error or ClusterDownError("The cluster has no shards")
    if not any(_home):
        if seeds and seeds[0].address is None:  # it stands for all until it says more
            seeds[0].leave_alone(error)
            await _settle_in([seeds[0]] * PARTS)
        else:
            await _settle_in([None] * PARTS, error)
    return error


async def _slots_of(shard: _Shard) -> tuple[_Shard, list | Exception]:
    """What it says about who has which slots, or why it does not."""
    try:
        return shard, await shard.redis.execute_command("CLUSTER", "SLOTS")
    except (RedisError, OSError) as e:
        return shard, e
    finally:
        if _shards.get(shard.address) is not shard:  # it was only asked this
            await shard.hang_up()


def _all_at_once(shards: list[_Shard]) -> Iterator[Awaitable[tuple[_Shard, list | Exception]]]:
    """What they say, the fastest first, so that nobody waits for one that is gone. Asks when the first is needed."""
    if shards:
        yield from asyncio.as_completed([_slots_of(shard) for shard in shards])


def _homes(slots: list, asked: _Shard) -> list[_Shard | None]:
    """The shard of each part, from ``[first slot, last slot, [host, port, ...] of the master, replicas...]``."""
    # A node that does not know under which name it is reached leaves its host out.
    here = asked.address[0] if asked.address else asked.redis.connection_pool.connection_kwargs.get("host", "localhost")
    ranges = [
        (first, last, (here if host in (None, "", "?") else host, port)) for first, last, (host, port, *_), *_ in slots
    ]
    found: dict[tuple[str, int], _Shard] = {}
    homes = []
    for slot in _SLOT_OF:
        address = next((address for first, last, address in ranges if first <= slot <= last), None)
        if address and address not in found:
            found[address] = _shards.get(address) or _Shard(address)
        homes.append(found.get(address))
    return homes


async def _settle_in(homes: list[_Shard | None], error: Exception | None = None) -> None:
    global _shards, _unknown
    _unknown = error
    gone, _shards = _shards, {shard.address: shard for shard in homes if shard}
    _home[:] = homes
    for address in gone.keys() - _shards.keys():
        await gone[address].hang_up()


def layout() -> list[list[int]]:
    """The parts of each shard. All in one as long as nobody knows better."""
    of_shard = defaultdict(list)
    for part in range(PARTS):
        of_shard[_home[part] if _home else None].append(part)
    return list(of_shard.values())


def reason(error: Exception) -> str:
    """For a line in the log. Printed with %r, the errors of Redis show their kind and not what is wrong."""
    return f"{type(error).__name__}: {error}"


# ─── Scripts ──────────────────────────────────────────────────


async def send(calls: list[Script]) -> list:
    """The answers of the scripts, with one round trip to each shard. One that failed has its error for an answer."""
    if not _home and (error := await _look()):
        return [error] * len(calls)
    answers = await _to_their_shards(calls)
    moved = [i for i, answer in enumerate(answers) if isinstance(answer, MovedError)]
    # Nothing ran there. Who says so knows of the change, others may not yet.
    if moved and not await _look(_home[calls[moved[0]].part]):
        for i, answer in zip(moved, await _to_their_shards([calls[i] for i in moved]), strict=True):
            answers[i] = answer
    return answers


async def _to_their_shards(calls: list[Script]) -> list:
    of_shard: dict[_Shard | None, list[int]] = defaultdict(list)
    for i, call in enumerate(calls):
        of_shard[_home[call.part]].append(i)
    if len(of_shard) == 1 and (shard := next(iter(of_shard))):
        return await shard.evaluate(calls)
    if None in of_shard:
        _look_soon()
    answers: list[Any] = [_unknown or ClusterDownError(f"No shard has the slot of part {x.part}") for x in calls]
    asked = [(shard, at) for shard, at in of_shard.items() if shard]
    for (_, at), found in zip(
        asked, await asyncio.gather(*(shard.evaluate([calls[i] for i in at]) for shard, at in asked)), strict=True
    ):
        for i, answer in zip(at, found, strict=True):
            answers[i] = answer
    return answers


async def run(calls: list[Script]) -> list:
    """The answers of the scripts. Raises when one failed, after the others ran."""
    answers = await send(calls)
    if error := next((x for x in answers if isinstance(x, Exception)), None):
        raise error
    return answers


async def run_one(call: Script) -> Any:
    [answer] = await run([call])
    return answer


class Lane:
    """Sends scripts of simultaneous callers together. Each shard has its own queue, so a slow one holds up nobody else.

    A script that failed has its error for an answer.
    """

    def __init__(self, size: int):
        self._queues = defaultdict(lambda: Batch(self._send, size))

    async def _send(self, calls: list[Script]) -> list:
        try:
            return await send(calls)
        except Exception as e:  # no request may fail because of Redis
            return [e] * len(calls)

    def ask(self, call: Script) -> asyncio.Future:
        shard = _home[call.part] if _home else None
        return self._queues[shard.address if shard else None].ask(call)


def forget() -> None:
    """Start over, as in a new process."""
    global _shards, _unknown, _looking, _look_at
    _shards, _unknown, _looking, _look_at = {}, None, None, 0.0
    _home.clear()
