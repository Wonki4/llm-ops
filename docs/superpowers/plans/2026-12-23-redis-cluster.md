# Redis Cluster Implementation Plan

**Goal:** The gateway counts limits and budgets on a Redis cluster (shards of a master and its replicas) as it does on a single Redis.

**Architecture:** Everything a call is held against belongs to one team or one person. These are divided into 64 parts, and all keys of a part share a hash tag, so they are in one slot. A new module `gateway/app/shards.py` knows the tags, which shard has which part, and how to send scripts there. The rest of the gateway names a part and keys without a tag. A single Redis is one shard with all parts.

**Tech Stack:** Python 3.11, redis-py 6 or newer (`redis.asyncio.Redis` per master, not `RedisCluster`: its pipeline refuses `EVALSHA`), Lua.

**Spec:** `docs/superpowers/specs/2026-12-23-redis-cluster-design.md`

## Global Constraints

- One code path: a single Redis uses the same names and scripts.
- No new setting. `APP_REDIS_URL` holds the address of one node; user, password, TLS and options hold for all nodes.
- Redis never blocks a request. What fails is one shard's or one part's matter, not everybody's.
- Money arrives once, whatever fails on the way.
- Redis 6 or newer. Scripts go to masters only.

## Review Focus

- A script whose keys are in two slots: works on a single Redis, fails on a cluster. Tags are added in one place, from the part of the script.
- A master dies: only its teams and people go uncounted, and its replica's address is learned without a restart.
- Slots move to another shard while calls and costs arrive.
- A team with tens of thousands of members: its list of costs is long.
- A cluster that announces no host, a host name, or an IPv6 address.

### Task 1: Parts and shards

**Files:** create `gateway/app/shards.py`, `gateway/tests/test_shards.py`; modify `gateway/tests/conftest.py` (the fixture `redis` takes a cluster as well, `cluster` skips on a single Redis).

**Produces:**
- `PARTS = 64`, `part_of(who: str) -> int`, `name(part: int, key: str) -> str`, `split(name: str) -> tuple[int, str]`, `ANY_PART` (a pattern for `SCAN`)
- `Script(part: int, lua: str, keys: list[str], args: list)`, keys without tag
- `send(calls) -> list` with errors as answers, `run(calls) -> list` raising the first one, `Lane(size).ask(call)`
- `layout() -> list[list[int]]` parts by shard, `neighbours(part) -> list[int]`, `is_away(error) -> bool`, `forget()`

- [ ] Tests: names are pinned; 3 to 8 shards get the same number of parts, give or take one; 100,000 people spread evenly; scripts of all parts arrive; a wrong map is corrected after `MOVED`; one shard away leaves the others alone; hosts `None`, `""` and `"?"` mean the asked one; user, password, TLS and options stay in the address of every node; a master that became a replica is left.
- [ ] Implement, run on both kinds of Redis, commit.

### Task 2: Counting by part

**Files:** modify `gateway/app/limit_rules.py` (`Limit.part`, `Budget.part`, `part_for(key_hash, owner)`), `gateway/app/rate_limit.py`, their tests.

- [ ] Tests: all limits and budgets of a team key have the part of the team, those of a personal key the part of the person; a part that cannot be counted pauses alone, a shard that is away pauses all its parts, one line in the log each.
- [ ] Implement, commit.

### Task 3: Costs by part

**Files:** modify `gateway/app/spend.py`, `gateway/app/ledger.py`, their tests.

- [ ] Tests: costs of one part wait while those of another arrive; a key without a known owner is written down and added to no total; totals are caught up shard by shard at the rate of one; a list of 12,000 rows goes to the portal in pieces, and again under the same numbers after a failure.
- [ ] Implement, commit.

### Task 4: Proof and guide

- [ ] The whole gateway suite on a single Redis and on a cluster of 3 masters and 3 replicas.
- [ ] Under load: stop a master, move slots, restart a node. Every cost arrives once, limits hold again.
- [ ] CPU per request on a single Redis before and after, throughput of a cluster.
- [ ] `docs/gateway-model-limits.md`: how to use a cluster, `cluster-require-full-coverage no`, new numbers.
