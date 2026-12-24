"""Finding the shard that holds a value, on a single Redis and on a cluster."""

import asyncio
import time
from collections import Counter
from urllib.parse import urlsplit

import pytest
from redis.asyncio import ConnectionPool, Redis
from redis.crc import key_slot
from redis.exceptions import ClusterDownError, ReadOnlyError, RedisError, ResponseError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeout

from app import shards
from app.config import settings
from app.shards import PARTS, Lane, Script, name, part_of

SET = "redis.call('SET', KEYS[1], ARGV[1]) return ARGV[1]"
SLOTS = 16384


def write(part, value="x", key="test"):
    return Script(part, SET, [key], [value])


# ─── Parts ────────────────────────────────────────────────────


def test_names_never_change():
    """Another version of the gateway must find the money the last one counted."""
    assert [name(part, "spend") for part in (0, 1, 57)] == ["{gw0-21}spend", "{gw1-153}spend", "{gw57-69}spend"]
    assert [part_of(who) for who in ("HONG", "team-x", "")] == [11, 61, 0]


def test_a_name_leads_back_to_its_part():
    assert shards.split(name(57, "spent:1mo:user:HONG:a{b}:c")) == (57, "spent:1mo:user:HONG:a{b}:c")


@pytest.mark.parametrize("masters", [1, 3, 4, 5, 6, 8, 16])
def test_every_shard_gets_as_many_parts(masters):
    of_shard = Counter(key_slot(name(part, "").encode()) * masters // SLOTS for part in range(PARTS))
    assert len(of_shard) == masters and max(of_shard.values()) - min(of_shard.values()) <= 1


def test_people_and_teams_spread_over_the_parts():
    of_part = Counter(part_of(f"person-{i}") for i in range(100_000))
    assert len(of_part) == PARTS and max(of_part.values()) < 1.2 * 100_000 / PARTS


# ─── Sending scripts ──────────────────────────────────────────


async def test_scripts_of_all_parts_arrive(redis):
    calls = [write(part, part) for part in range(PARTS)]
    assert await shards.run(calls) == [str(part) for part in range(PARTS)]
    assert await redis.mget([name(part, "test") for part in range(PARTS)]) == [str(part) for part in range(PARTS)]


async def test_a_cluster_is_found_through_one_of_its_nodes(cluster):
    await shards.run([write(0)])
    layout = shards.layout()
    assert sorted(map(len, layout)) == [21, 21, 22]
    assert sorted(part for parts in layout for part in parts) == list(range(PARTS))


async def test_a_single_redis_has_all_parts(redis, single):
    await shards.run([write(0)])
    assert shards.layout() == [list(range(PARTS))]


async def test_one_script_that_fails_does_not_disturb_the_others(redis):
    odd = Script(1, "return redis.call('GET', KEYS[1], 'too much')", ["test"], [])
    first, failed, last = await shards.send([write(0), odd, write(2)])
    assert (first, last) == ("x", "x") and isinstance(failed, ResponseError)
    with pytest.raises(ResponseError):
        await shards.run([write(0), odd])


async def test_scripts_that_redis_forgot_are_loaded_again(redis):
    await shards.run([write(part) for part in range(PARTS)])
    await redis.script_flush()
    assert await shards.run([write(part, "y") for part in range(PARTS)]) == ["y"] * PARTS


async def test_callers_at_the_same_time_share_round_trips(redis, monkeypatch):
    await shards.run([write(0)])
    sent, send = [], shards.send

    async def counting(calls):
        sent.append(len(calls))
        return await send(calls)

    monkeypatch.setattr(shards, "send", counting)
    lane = Lane(200)
    assert await asyncio.gather(*(lane.ask(write(i % PARTS, i)) for i in range(1000))) == [str(i) for i in range(1000)]
    assert len(sent) <= 6 * len(shards.layout()) and max(sent) <= 200


# ─── When the shards change ───────────────────────────────────


async def test_a_part_that_moved_is_found_again(cluster):
    await shards.run([write(0)])
    shards._home.reverse()  # what the gateway believes is wrong now
    assert await shards.run([write(part, part) for part in range(PARTS)]) == [str(part) for part in range(PARTS)]
    assert sorted(map(len, shards.layout())) == [21, 21, 22]
    assert await cluster.get(name(3, "test")) == "3"


async def test_everybody_waits_for_the_same_question(cluster, monkeypatch):
    asked, look = [], shards._find_shards

    async def counting(*args):
        asked.append(1)
        return await look(*args)

    monkeypatch.setattr(shards, "_find_shards", counting)
    await asyncio.gather(*(shards.run([write(i % PARTS)]) for i in range(100)))
    assert len(asked) == 1


def beside(part):
    return next(parts for parts in shards.layout() if part in parts)


async def test_a_shard_that_is_away_leaves_the_others_alone(cluster):
    await shards.run([write(0)])
    away = beside(0)
    shards._home[0].redis = Redis(host="127.0.0.1", port=1, decode_responses=True)
    answers = await shards.send([write(part) for part in range(PARTS)])
    assert [part for part, x in enumerate(answers) if isinstance(x, RedisConnectionError)] == away
    assert [x for x in answers if not isinstance(x, Exception)] == ["x"] * (PARTS - len(away))


async def test_after_a_failure_the_shards_are_asked_who_has_what(cluster):
    """A replica took over: its address is new, and the others know it."""
    await shards.run([write(0)])
    lost = shards._home[0]
    shards._shards.pop(lost.address)
    wrong = shards._Shard(("127.0.0.1", 1))
    shards._shards[wrong.address] = wrong
    shards._home[:] = [wrong if shard is lost else shard for shard in shards._home]
    assert isinstance((await shards.send([write(0)]))[0], RedisConnectionError)
    await shards._looking
    assert await shards.run([write(0, "found")]) == ["found"]
    assert shards._home[0].address == lost.address


async def test_a_slow_shard_does_not_hold_up_the_others(cluster, monkeypatch):
    await shards.run([write(0)])
    slow, evaluate = shards._home[0], shards._Shard.evaluate

    async def late(self, calls):
        if self is slow:
            await asyncio.sleep(0.3)
        return await evaluate(self, calls)

    monkeypatch.setattr(shards._Shard, "evaluate", late)
    lane, elsewhere = Lane(200), next(p for p in range(PARTS) if p not in beside(0))
    waiting = lane.ask(write(0))
    assert await asyncio.wait_for(lane.ask(write(elsewhere)), timeout=0.2) == "x"
    assert not waiting.done() and await waiting == "x"


@pytest.fixture
async def never_answers(redis, monkeypatch):
    """The shard of part 0 lets everybody wait 0.2 seconds, for nothing. The list has a number for each time."""
    await shards.run([write(0)])
    gone, evaluate, tried = shards._home[0], shards._Shard._evaluate, []

    async def late(self, calls):
        if self is not gone:
            return await evaluate(self, calls)
        tried.append(len(calls))
        await asyncio.sleep(0.2)
        raise RedisTimeout("no answer")

    monkeypatch.setattr(shards._Shard, "_evaluate", late)
    return tried


async def test_only_the_first_ones_wait_for_a_shard_that_does_not_answer(never_answers, monkeypatch):
    began, lane = time.perf_counter(), Lane(200)
    answers = await asyncio.gather(*(lane.ask(write(0)) for _ in range(1000)))
    assert time.perf_counter() - began < 0.35, "not 0.2 seconds for each 200"
    assert all(isinstance(answer, RedisTimeout) for answer in answers) and never_answers == [200]
    monkeypatch.setattr(shards, "monotonic", lambda: time.monotonic() + 1.1)
    await lane.ask(write(0))
    assert never_answers == [200, 1], "it is tried again after a second"


async def test_an_outage_is_no_reason_to_ask_for_the_shards_all_the_time(never_answers, monkeypatch):
    asked, find = [], shards._find_shards

    async def counting(*args):
        asked.append(1)
        return await find(*args)

    monkeypatch.setattr(shards, "_find_shards", counting)
    for _ in range(50):
        await shards.send([write(0)])
        await asyncio.sleep(0.002)
    assert len(asked) == 1


async def test_an_unreachable_redis_is_an_answer_and_not_an_error(redis, monkeypatch):
    for url in ("redis://127.0.0.1:1/0", "no address at all"):
        monkeypatch.setattr(settings, "redis_url", url)
        shards.forget()
        for _ in range(2):
            [answer] = await shards.send([write(0)])
            assert isinstance(answer, RedisConnectionError | ValueError)


async def test_an_address_of_something_else_is_an_answer_and_not_an_error(redis, monkeypatch):
    async def web_server(reader, writer):
        await reader.read(10)
        writer.write(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        writer.close()

    async with await asyncio.start_server(web_server, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(settings, "redis_url", f"redis://127.0.0.1:{port}/0")
        shards.forget()
        for _ in range(2):
            [answer] = await shards.send([write(0)])
            assert isinstance(answer, RedisError)


async def test_a_connection_that_does_not_close_is_no_error(cluster, monkeypatch):
    await shards.run([write(0)])

    async def stuck(self, *args, **kwargs):
        raise RedisTimeout("cannot say goodbye")

    monkeypatch.setattr(ConnectionPool, "disconnect", stuck)
    shards._shards["127.0.0.1", 1] = shards._Shard(("127.0.0.1", 1))  # one that is gone
    shards._home.reverse()
    assert await shards.run([write(part, part) for part in range(PARTS)]) == [str(part) for part in range(PARTS)]


async def test_whatever_goes_wrong_is_an_answer_to_those_who_wait(monkeypatch):
    async def broken(calls):
        raise KeyError("nobody thought of this")

    monkeypatch.setattr(shards, "send", broken)
    answers = await asyncio.wait_for(asyncio.gather(*(Lane(2).ask(write(0)) for _ in range(3))), timeout=1)
    assert all(isinstance(answer, KeyError) for answer in answers)


@pytest.mark.parametrize("later", [0, 1.1])
async def test_a_redis_that_was_away_at_the_start_is_found_later(redis, monkeypatch, later):
    find = Redis.execute_command

    async def nobody(self, *command, **options):
        raise RedisConnectionError("nobody there")

    monkeypatch.setattr(Redis, "execute_command", nobody)
    assert isinstance((await shards.send([write(0)]))[0], RedisConnectionError)
    monkeypatch.setattr(Redis, "execute_command", find)
    monkeypatch.setattr(shards, "monotonic", lambda: time.monotonic() + later)
    answers = await shards.send([write(part) for part in range(PARTS)])
    if later:
        assert answers == ["x"] * PARTS
    else:
        assert all(isinstance(answer, RedisConnectionError) for answer in answers), "nobody waits for it for a second"


async def test_a_master_that_became_a_replica_is_left(redis, single):
    """Behind an address that always leads to the master, old connections still end at the old one."""
    await shards.run([write(0)])
    before = {c["id"] for c in await redis.client_list()}
    try:
        await redis.replicaof("127.0.0.1", 1)
        [answer] = await shards.send([write(0)])
        assert isinstance(answer, ReadOnlyError)
    finally:
        await redis.replicaof("NO", "ONE")
    assert await shards.run([write(0)]) == ["x"]
    assert {c["id"] for c in await redis.client_list()} - before, "a new connection"


async def test_redis_6_says_it_in_other_words(redis):
    """It wraps the error of a command into one of the script."""
    words = "ERR Error running script (call to f_1): @user_script:1: @user_script: 1: -READONLY You can't write."
    [answer] = await shards.send([Script(0, "return redis.error_reply(ARGV[1])", ["test"], [words])])
    assert isinstance(answer, ReadOnlyError)


# ─── Several addresses ────────────────────────────────────────


def node_of(url):
    return urlsplit(url).netloc


async def test_a_cluster_is_found_through_any_of_several_addresses(cluster, monkeypatch):
    for nodes in (f"127.0.0.1:1,{node_of(settings.redis_url)}", f"{node_of(settings.redis_url)}, 127.0.0.1:1"):
        monkeypatch.setattr(settings, "redis_url", f"redis://{nodes}")
        shards.forget()
        assert await shards.run([write(part, part) for part in range(PARTS)]) == [str(part) for part in range(PARTS)]
        assert sorted(map(len, shards.layout())) == [21, 21, 22]


async def test_an_address_that_does_not_answer_keeps_nobody_waiting(cluster, monkeypatch):
    async def silent(reader, writer):
        await reader.read()
        writer.close()

    async with await asyncio.start_server(silent, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setattr(settings, "redis_url", f"redis://127.0.0.1:{port},{node_of(settings.redis_url)}")
        shards.forget()
        before = time.monotonic()
        assert await shards.run([write(0)]) == ["x"]
        assert time.monotonic() - before < 0.5
        await asyncio.sleep(1.1)  # until the other question was given up


async def test_several_addresses_are_never_a_single_redis(redis, single, monkeypatch):
    """Which of them answers first may differ from gateway to gateway, and each would count for itself."""
    later = 0
    monkeypatch.setattr(shards, "monotonic", lambda: time.monotonic() + later)
    monkeypatch.setattr(settings, "redis_url", f"redis://127.0.0.1:1,{node_of(settings.redis_url)}")
    shards.forget()
    for later in (0, 0, 2, 4):
        [answer] = await shards.send([write(0)])
        assert isinstance(answer, ResponseError) and "cluster support disabled" in str(answer)
        await shards._looking
    assert await redis.keys("*") == []


async def test_several_addresses_nobody_answers_at_are_asked_again(cluster, monkeypatch):
    later = 0
    monkeypatch.setattr(shards, "monotonic", lambda: time.monotonic() + later)
    there = node_of(settings.redis_url)
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1,127.0.0.1:2")
    shards.forget()
    for _ in range(2):
        assert isinstance((await shards.send([write(0)]))[0], RedisConnectionError)
    monkeypatch.setattr(settings, "redis_url", f"redis://127.0.0.1:1,{there}")
    later = 2
    assert isinstance((await shards.send([write(0)]))[0], RedisConnectionError), "nobody waits for it"
    await shards._looking
    assert await shards.run([write(0)]) == ["x"]


async def test_the_addresses_are_asked_again_once_all_shards_are_gone(cluster, monkeypatch):
    monkeypatch.setattr(settings, "redis_url", f"redis://127.0.0.1:1,{node_of(settings.redis_url)}")
    shards.forget()
    gone = shards._Shard(("127.0.0.1", 2))
    await shards._settle_in([gone] * PARTS)
    assert isinstance((await shards.send([write(0)]))[0], RedisConnectionError)
    await shards._looking
    assert await shards.run([write(0)]) == ["x"]


async def test_several_addresses_share_the_login_and_the_options(says, monkeypatch):
    says([], "rediss://us%40er:pa%2Fss@10.0.0.1:7001,[fd00::1]:7002,redis.example/0?ssl_cert_reqs=none")
    asked = []

    async def execute(self, *command):
        asked.append(self.connection_pool.connection_kwargs)
        raise RedisConnectionError("nobody there")

    monkeypatch.setattr(Redis, "execute_command", execute)
    assert isinstance(await shards._find_shards(), RedisConnectionError)
    assert {(o["host"], o["port"]) for o in asked} == {("10.0.0.1", 7001), ("fd00::1", 7002), ("redis.example", 6379)}
    assert {(o["username"], o["password"], o["ssl_cert_reqs"]) for o in asked} == {("us@er", "pa/ss", "none")}


@pytest.mark.parametrize("nodes", ["seed:7000", "seed:7000/0", "seed:7000,seed:7009", "seed:7000,seed:7009/0"])
async def test_a_line_break_at_the_end_does_no_harm(says, nodes):
    """Secrets often have one."""
    says([[0, SLOTS - 1, ["10.0.0.1", 7001, "id-1"]]], f"redis://:secret@{nodes}\n")
    assert await shards._find_shards() is None
    [(address, shard)] = shards._shards.items()
    options = shard.redis.connection_pool.connection_kwargs
    assert address == (options["host"], options["port"]) == ("10.0.0.1", 7001) and options["password"] == "secret"


@pytest.mark.parametrize("nodes", ["10.0.0.1:6379", "10.0.0.1:6379,10.0.0.2:6379"])
async def test_an_address_nobody_can_read_does_not_show_the_password(monkeypatch, nodes):
    monkeypatch.setattr(settings, "redis_url", f"redis://:sec/ret@{nodes}")
    shards.forget()
    for _ in range(2):
        [answer] = await shards.send([write(0)])
        assert isinstance(answer, ValueError) and "APP_REDIS_URL" in str(answer) and "sec" not in shards.reason(answer)
    shards.forget()


async def test_several_addresses_nobody_can_read_are_an_answer_and_not_an_error(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1,127.0.0.1:port")
    shards.forget()
    for _ in range(2):
        [answer] = await shards.send([write(0)])
        assert isinstance(answer, ValueError) and "APP_REDIS_URL" in str(answer)
    shards.forget()


# ─── What a cluster says about itself ─────────────────────────

HALF = SLOTS // 2


@pytest.fixture
def says(monkeypatch):
    """``says(slots)``: what the first node answers to CLUSTER SLOTS."""

    def answer(slots, url="redis://seed:7000"):
        async def execute(self, *command):
            assert command == ("CLUSTER", "SLOTS")
            return slots

        monkeypatch.setattr(settings, "redis_url", url)
        monkeypatch.setattr(Redis, "execute_command", execute)
        shards.forget()

    yield answer
    shards.forget()


@pytest.mark.parametrize("host", [None, "", "?"])
async def test_a_node_without_a_host_is_where_we_asked(says, host):
    says([[0, HALF - 1, [host, 7001, "id-1"], ["10.0.0.9", 7003, "id-3"]], [HALF, SLOTS - 1, [host, 7002, "id-2", []]]])
    assert await shards._find_shards() is None
    assert set(shards._shards) == {("seed", 7001), ("seed", 7002)}


async def test_every_node_is_asked_the_way_the_first_one_was(says):
    url = "rediss://us%40er:pa%2Fss@seed:7000/0?ssl_cert_reqs=none"
    says([[0, HALF - 1, ["a.example", 7001, "id-1"]], [HALF, SLOTS - 1, ["fd00::1", 7002, "id-2"]]], url)
    assert await shards._find_shards() is None
    options = [shard.redis.connection_pool.connection_kwargs for shard in shards._shards.values()]
    assert [(o["host"], o["port"]) for o in options] == [("a.example", 7001), ("fd00::1", 7002)]
    assert {(o["username"], o["password"], o["ssl_cert_reqs"]) for o in options} == {("us@er", "pa/ss", "none")}
    assert all("SSL" in shard.redis.connection_pool.connection_class.__name__ for shard in shards._shards.values())


async def test_a_part_that_no_shard_has_is_away(says):
    says([[HALF, SLOTS - 1, ["10.0.0.1", 7001, "id-1"]]])
    [answer] = await shards.send([write(0)])
    assert isinstance(answer, ClusterDownError) and "0" in str(answer)


async def test_a_part_that_no_shard_had_is_looked_for_again(cluster):
    await shards.run([write(0)])
    shards._home[0] = None  # as while the cluster is being put together
    assert isinstance((await shards.send([write(0)]))[0], ClusterDownError)
    await shards._looking
    assert await shards.run([write(0)]) == ["x"]


async def test_a_node_that_knows_no_slots_is_not_believed(says, monkeypatch):
    """One that restarted without its memory, while the others go on."""
    says([[0, SLOTS - 1, ["10.0.0.1", 7001, "id-1"]]])
    assert await shards._find_shards() is None
    knowing, forgetful = shards._shards["10.0.0.1", 7001], shards._Shard(("10.0.0.2", 7002))
    shards._shards[forgetful.address] = forgetful

    async def execute(self, *command):
        return [] if self is forgetful.redis else [[0, SLOTS - 1, ["10.0.0.1", 7001, "id-1"]]]

    monkeypatch.setattr(Redis, "execute_command", execute)
    assert await shards._find_shards(forgetful) is None
    assert shards._home == [knowing] * PARTS


@pytest.fixture
async def two_masters(says, monkeypatch):
    """Each has half of the slots. ``answers[port]`` is what one says about the cluster, or its error."""
    both = [[0, HALF - 1, ["10.0.0.1", 7001, "id-1"]], [HALF, SLOTS - 1, ["10.0.0.2", 7002, "id-2"]]]
    says(both)
    assert await shards._find_shards() is None
    answers = {7001: both, 7002: both}

    async def execute(self, *command):
        answer = answers[self.connection_pool.connection_kwargs["port"]]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(Redis, "execute_command", execute)
    return answers


async def test_a_master_that_was_cut_off_is_not_believed(two_masters, monkeypatch):
    """The others gave its slots to a replica. It does not know, but it knows that it is alone."""
    two_masters[7002] = [[0, HALF - 1, ["10.0.0.3", 7003, "id-3"]], [HALF, SLOTS - 1, ["10.0.0.2", 7002, "id-2"]]]

    async def alone(self, calls):
        return [ClusterDownError("The cluster is down")] * len(calls)

    monkeypatch.setattr(shards._Shard, "_evaluate", alone)
    await shards.send([write(0)])
    await shards._looking
    assert {shard.address for shard in shards._home} == {("10.0.0.2", 7002), ("10.0.0.3", 7003)}


async def test_an_odd_answer_of_one_node_does_not_mean_that_there_is_no_cluster(two_masters):
    two_masters[7001] = ResponseError("max number of clients + cluster connections reached")
    assert await shards._find_shards() is None
    assert sorted(map(len, shards.layout())) == [PARTS // 2, PARTS // 2]


async def test_a_node_that_knows_a_part_is_believed_more_than_one_that_knows_nothing(two_masters):
    two_masters[7001] = []
    two_masters[7002] = two_masters[7000] = [[HALF, SLOTS - 1, ["10.0.0.2", 7002, "id-2"]]]
    assert await shards._find_shards() is None
    assert [part for part, shard in enumerate(shards._home) if shard] == list(range(PARTS // 2, PARTS))
