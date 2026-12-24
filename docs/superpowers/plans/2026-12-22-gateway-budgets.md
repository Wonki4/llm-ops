# Gateway Budgets Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A super user sets a monthly budget per model, or over all models, for a user's personal keys, a user inside a team, a key and a team. The gateway works out what every answer costs and enforces the budgets, apart from LiteLLM.

**Architecture:** The gateway multiplies the tokens of each answer by the prices the backend sends with the rules, and adds the cost to totals in Redis that it checks before the next call. The same costs gather in 64 Redis lists that the gateways hand to the backend once a minute. The portal database is the ledger, and a missing total in Redis is loaded from it.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, redis-py asyncio with Lua, pytest, Next.js 16, React Query, next-intl.

**Spec:** `docs/superpowers/specs/2026-12-22-gateway-budgets-design.md`

## Global Constraints

- Scopes, the same four strings everywhere: `user` (personal keys only), `team_user`, `key`, `team`. Model `*` means all models together.
- Subject columns `team_id`, `user_id`, `key_hash` are not null and default to the empty string. All empty is the default rule. The most specific rule wins and replaces the default. An empty amount in an exception means unlimited, `$0` blocks from the start.
- Money is an integer in nano-dollars (`$1 = 10**9`) everywhere except in the portal API and on screens, where it is dollars.
- Months run from the 1st at 00:00 in `settings.schedule_timezone` (default `Asia/Seoul`), named `2026-12`.
- A budget blocks when the month's spend is equal to or above it. Nothing is reserved.
- An answer costs money once, for one model. A failed request costs nothing.
- Redis or backend trouble never blocks a request.
- Without `APP_REDIS_URL` the gateway behaves exactly as today. No new settings.
- 429 text: `Budget reached for model glm-5: $50.00 per month per user (personal keys). It starts again on 2027-01-01.` Code `budget_exceeded`, header `x-should-retry: false`, no `Retry-After`.
- Raw keys never leave the gateway for the backend and are never logged. Only super users change budgets.
- LiteLLM's budgets, the usage screens and the budget MCP stay as they are.
- Do not edit `model_demand.py`, `model_deployments.py`, `deployment_capacity.py`, `capacity_*.py`, `model-demand.tsx` or `deployment-capacity.tsx`: another branch owns them.
- Translations: ko and en edited together as text edits.
- `pytest` means `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest -q -p no:cacheprovider`, run inside `backend/` or `gateway/`. Tests against a real store need `RATE_LIMIT_TEST_DATABASE_URL` (throwaway `postgres:16-alpine`) and `RATE_LIMIT_TEST_REDIS_URL` (throwaway `redis:7-alpine`).
- Do not touch the user's compose stack or `litellm_portal_main`. Do not push.

## Decisions Beyond the Spec

1. Money goes to Redis apart from the token correction. Money has to be sent until it arrives, a token correction is worthless after its minute.
2. The batch number of the spec is a counter per gateway process. A gateway sends one batch at a time, so Redis keeps one number per gateway instead of one per batch.
3. The gateway finds the owner of every key it forwards, not only for models with rules, because every answer is recorded.
4. If the answering deployment is unknown and several could have answered, each of the four prices is the highest among them.
5. An answer without any tokens is not recorded.
6. The first month without budgets is a step in the operating document, not a rule in the code.
7. When a new budget applies and LiteLLM has none for that subject, the old budget card is hidden, because "unlimited" beside a budget would confuse. When both apply it is titled "기존 예산".
8. At most 64 handed-over lists wait at a time. While the backend is away the open lists keep adding up instead, so Redis does not fill.

## Review Focus

- A gateway that is newer than the backend gets rules without budgets, prices and months: the rate limits must go on working. (Task 4)
- The ledger cannot be written while the backend still answers other questions: limits for new keys must not switch off. (Task 7)
- A model name with a NUL character or 5,000 characters in one record must not keep the other records of its list from being written. (Task 1)
- A gateway is stopped during a rolling update right after an answer ended: the cost of that answer must still reach Redis. (Task 6)
- A client hangs up between the last word and the usage of a chat stream: the real tokens count, and the client's connection does not wait. (Task 8)

---

### Task 1: The ledger in the portal database

**Files:** Create `backend/app/db/models/custom_model_budget.py`, `backend/app/db/models/custom_model_spend.py`, `backend/migrations/versions/077_model_budgets.py`, `backend/app/services/model_budgets.py`, `backend/tests/test_model_budgets.py`. Modify `backend/app/db/models/__init__.py`, `backend/app/services/model_rate_limits.py`, `backend/app/api/model_rate_limits.py`, `backend/app/api/external.py`.

**Interfaces:**
- Consumes: `schedule_tz()` from `app.jobs.apply_cost_schedule`. `key_owners` moves from `api/model_rate_limits.py` to `services/model_rate_limits.py`, because Task 2 makes the API import this service.
- Produces:
  - `CustomModelBudget(id, model, scope, team_id, user_id, key_hash, nanos: int | None, updated_by, updated_at)`, unique constraint `uq_custom_model_budget_subject`, otherwise like `CustomModelRateLimit`
  - `CustomModelSpend`, primary key `(month String(7), key_hash String(64), user_id, team_id, model, deployment_id String(256))`, then `nanos, requests, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens` BigInteger; indexes `(month, user_id)` and `(month, team_id, user_id) WHERE team_id <> ''`
  - `CustomSpendBatch(id String(64) primary key, received_at)` with an index on `received_at`
  - Revision `077_model_budgets`, down revision `076_model_rate_limits`
  - `class Subject(NamedTuple): scope: str; team_id: str = ""; user_id: str = ""; key_hash: str = ""`
  - `class SpendRow(NamedTuple): month, key_hash: str; user_id, team_id: str | None; model, deployment_id: str; nanos, requests, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens: int`
  - `months(now: datetime, count: int = 3) -> list[tuple[str, int]]`: name and the epoch second it ends
  - `async add_spend(db, litellm_db, batch_id: str, rows: list[SpendRow]) -> bool`: False when the batch is known
  - `async spend_of(db, month: str, subjects: Iterable[Subject]) -> dict[Subject, dict[str, int]]`: nanos by model

- [ ] **Step 1: Write the failing tests** in `test_model_budgets.py`, with the `db` fixture of `test_model_rate_limits_api.py` extended by the three new tables.

```python
def test_a_month_starts_on_the_first_in_korea():
    turn = datetime(2026, 12, 31, 15, tzinfo=UTC)
    assert months(turn - timedelta(seconds=1))[0] == ("2026-12", 1798729200)
    assert [name for name, _ in months(turn)] == ["2027-01", "2027-02", "2027-03"]

async def test_personal_and_team_keys_add_up_apart(db):
    # HONG spent $30 (KEY2) and $25 with two personal keys and $40 (KEY1) with a key of team-x, all on glm-5
    spent = await spend_of(db, "2026-12", [Subject("user", user_id="HONG"), Subject("team_user", "team-x", "HONG"), Subject("key", key_hash=KEY2), Subject("team", "team-x")])
    assert [s["glm-5"] // 10**9 for s in spent.values()] == [55, 40, 30, 40]

async def test_a_batch_sent_again_adds_nothing(db): ...          # True, then False, and the sum is that of one
async def test_two_sends_at_the_same_moment_add_once(): ...       # two connections, asyncio.gather, committed tables dropped afterwards
async def test_an_unknown_owner_is_filled_in(db): ...             # user_id=None, team_id=None on KEY1 ends in HONG, team-x, merged with a row that names them
async def test_a_deleted_key_is_recorded_without_an_owner(db): ... # user_id "" and team_id ""
async def test_an_odd_name_does_not_stop_the_batch(db): ...       # models "a\x00b" and "x" * 5000 are stored as "ab" and "x" * 256, the third row too
async def test_batch_numbers_older_than_a_day_go_away(db): ...
```

- [ ] **Step 2:** `pytest tests/test_model_budgets.py`. Expected: import error for `app.services.model_budgets`.
- [ ] **Step 3: Implement.** `add_spend` runs in one transaction: insert the number `ON CONFLICT DO NOTHING RETURNING`, return False without a row; fill owners through `key_owners` for rows whose `user_id` is None; clean names; merge rows with the same key in Python and sort them by it, so that two batches never lock rows in opposite order; `INSERT ... ON CONFLICT DO UPDATE` adding all six numbers in chunks of 2,000 rows; delete numbers older than a day with `FOR UPDATE SKIP LOCKED`; commit. `spend_of` runs one grouped query per scope with `= ANY(:ids)`. `user` counts rows with `team_id = ''`.
- [ ] **Step 4:** `pytest tests/test_model_budgets.py`. Expected: all pass. Then `alembic upgrade head`, `alembic downgrade 076_model_rate_limits`, `alembic upgrade head` on an empty throwaway database, and `alembic heads` prints one head.
- [ ] **Step 5:** Commit `feat: keep what every key spends per model and month`.

### Task 2: What the backend tells the gateway

**Files:** Create `backend/app/services/model_prices.py`, `backend/tests/test_model_prices.py`. Modify `backend/app/services/model_rate_limits.py`, `backend/app/api/model_rate_limits.py`, `backend/app/api/external.py`, `backend/tests/test_model_rate_limits.py`, `backend/tests/test_model_rate_limits_api.py`, `backend/tests/test_model_budgets.py`.

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `current_prices(deployment: dict, now: datetime) -> list[float]`: dollars per token for input, output, cache read, cache write
  - `served_models(litellm) -> Served | None` in place of `model_names`; `Served(names: Names, deployments: list[dict])`, cached as today
  - `GET /api/external/rate-limits` → today's `rules` and `names`, plus `budgets: [{model, scope, team_id, user_id, key_hash, nanos}]`, `prices: {deployment_id: [4 floats]} | null`, `months: [[name, ends_at], ...]`
  - `POST /api/external/spend {id, rows: [[...]]}` with each row in the order of `SpendRow` → `{added: bool}`
  - `POST /api/external/spend-totals {month, totals: [{scope, team_id, user_id, key_hash, model}]}`, at most 1,000 → `{nanos: [int]}` in the same order; `*` is the sum over all models

- [ ] **Step 1: Write the failing tests.** Prices follow LiteLLM's `apply_off_peak_pricing`: `off_peak_pricing.hours_utc` (a string or a list) holds every day, `windows` entries hold on their `weekdays` (1 to 7 or English names, none means every day) in the calendar of `weekday_timezone` (default UTC); a window may pass midnight, start equal to end is the whole day, the start is inside and the end is not; a rate the block leaves out keeps its normal price.

```python
@pytest.mark.parametrize(("at", "price"), [
    ("2026-12-22T00:59:00+00:00", 2e-6), ("2026-12-22T01:00:00+00:00", 1e-6),
    ("2026-12-22T09:00:00+00:00", 2e-6), ("2026-12-23T01:00:00+00:00", 2e-6)])   # the 22nd is a Tuesday
def test_the_price_of_the_hour(at, price):
    deployment = {"litellm_params": {"input_cost_per_token": 2e-6}, "model_info": {"output_cost_per_token": 5e-6,
        "off_peak_pricing": {"input_cost_per_token": 1e-6, "windows": [{"weekdays": [2], "hours_utc": "01:00-09:00"}]}}}
    assert current_prices(deployment, datetime.fromisoformat(at)) == [price, 5e-6, 0.0, 0.0]

def test_a_window_past_midnight(): ...                      # "22:00-02:00" holds at 23:00 and 01:59, not at 02:00
async def test_the_gateway_gets_budgets_prices_and_months(gateway, db): ...
async def test_prices_are_unknown_until_litellm_answered(gateway, db): ...   # prices is null, budgets and months are there
async def test_totals_come_in_the_order_they_were_asked(gateway, db): ...    # glm-5, "*" and a model nobody used → [55e9, 60e9, 0]
```

  The permission tests of the external API get the two new routes.
- [ ] **Step 2:** `pytest tests/test_model_prices.py tests/test_model_rate_limits_api.py tests/test_model_budgets.py`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** Prices are worked out when the gateway asks, from the cached deployments, so a price that changes with the hour is never older than the gateway's own 30 seconds.
- [ ] **Step 4:** Run the same command and `pytest tests/test_model_rate_limits.py`. Expected: all pass.
- [ ] **Step 5:** Commit `feat: send budgets, prices and months to the gateway, and take what was spent`.

### Task 3: Portal API for budgets

**Files:** Create `backend/app/api/model_budgets.py`, `backend/tests/test_model_budgets_api.py`. Modify `backend/app/main.py`.

**Interfaces:**
- Consumes: `spend_of`, `months`, `Subject` (Task 1); `pick`, `Caller`, `subject_error`, `_team_names`, `_keys`, `_source` as in `api/model_rate_limits.py`.
- Produces:
  - `GET /api/admin/model-budgets?model=` → `{budgets: [{id, model, scope, team_id, team_alias, user_id, key_hash, key_alias, key_owner, budget, updated_by, updated_at}]}`, `model=*` included
  - `PUT /api/admin/model-budgets {model, scope, team_id, user_id, key_hash, budget: number | null}`: 0 to 1,000,000,000 dollars with at most two decimals. An empty default deletes the row, an empty exception is kept
  - `DELETE /api/admin/model-budgets/{id}`
  - `GET /api/admin/model-budgets/applied?user_id=` or `?team_id=`, and `GET /api/me/model-budgets[?team_id=]` → `{month, starts_again: "2027-01-01", subjects: [{scope, team_id, team_alias, user_id, key_hash, key_alias, models: [{model, spent: number | null, budget: number | null, source, rule_id}]}]}`

  A user gets the subject `user` and one `key` per key; the admin's `?user_id=` adds `team_user` and `team` for each team. `/api/me` with `team_id` gives `team` and `team_user` of that team and answers 403 outside it. `?team_id=` gives the team, the limit for each member (`user_id` empty, `spent` null) and the members with their own rule. `models` holds every model with a budget or with spend this month, `*` first. A subject no budget rule applies to is left out.

- [ ] **Step 1: Write the failing tests.**

```python
async def test_only_super_users_change_budgets(client): ...
@pytest.mark.parametrize("bad", [{"budget": -1}, {"budget": 0.001}, {"model": "a,b"}, {"model": " "}, {"scope": "team", "user_id": "HONG"}])
async def test_bad_budgets_are_refused(client, bad): ...    # 422
async def test_a_user_sees_spend_beside_budgets(client, db):
    # default user budget $50 on "*" and $20 on glm-5; HONG spent $12 on glm-5 and $20.10 on qwen3-coder with personal keys
    assert user_subject["models"] == [
        row("*", 32.10, 50), row("glm-5", 12, 20), row("qwen3-coder", 20.10, None)]
async def test_a_subject_without_a_budget_is_left_out(client, db): ...
async def test_a_member_sees_only_their_own_teams(client, db): ...           # 403 for team-z
async def test_a_team_page_lists_the_members_with_their_own_budget(client, db): ...
async def test_removing_and_setting_a_budget_again_keeps_the_spend(client, db): ...
```

- [ ] **Step 2:** `pytest tests/test_model_budgets_api.py`. Expected: 404 for every route.
- [ ] **Step 3: Implement.** Move the helpers both files use from `api/model_rate_limits.py` to `services/model_rate_limits.py` without the leading underscore. Ask `spend_of` once per request for all subjects.
- [ ] **Step 4:** Run `pytest tests --ignore=tests/e2e`. Expected: no failures beyond the 17 known ones in `test_keys.py`, `test_me.py`, `test_team_requests.py`, `test_teams.py`.
- [ ] **Step 5:** Commit `feat: read and change budgets in the portal API`.

### Task 4: Budgets, prices and months in the gateway's memory

**Files:** Modify `gateway/app/limit_rules.py`, `gateway/tests/limit_state.py`, `gateway/tests/test_limit_rules.py`.

**Interfaces:**
- Consumes: the answer of `GET /api/external/rate-limits` (Task 2).
- Produces:
  - `Budget(scope: str, subject: str, model: str, nanos: int, who: tuple[str, str, str])`, frozen; `who` is team, user, key as `spend-totals` takes them
  - `async budgets_for(key: str, names: Sequence[str]) -> list[Budget]`: for every model the names may mean and for `*`, without repeats
  - `async owner_of(key: str) -> tuple[str, str] | None`
  - `subjects_of(key_hash: str, owner: tuple[str, str] | None) -> list[tuple[str, str]]`: scope and subject of every total the call counts for; only the key when the owner is unknown
  - `known() -> Rules | None`: the last rules read, however old. `Rules` (today's `_Rules`) gains `prices: dict[str, tuple[float, float, float, float]]`, `months: list[tuple[str, int]]`, `month(now: float) -> str | None`, `starts_again(month: str) -> str`
  - `PlayedBackend` gains `budgets`, `prices`, `months`, `totals: dict[tuple, int]`, `written: dict[str, list]` and answers the two new routes; `budget(scope, nanos, model="A", **subject)` beside `rule`

- [ ] **Step 1: Write the failing tests.**

```python
async def test_a_model_and_all_models_have_budgets_for_each_subject(backend):
    backend.owners[hash_key("sk-team")] = ["HONG", "team-x"]
    backend.budgets = [budget(s, 5, model=m) for s in SCOPES for m in ("A", "*")]
    found = await budgets_for("sk-team", ["A"])
    assert {(b.scope, b.model) for b in found} == {(s, m) for s in ("team_user", "key", "team") for m in ("A", "*")}

async def test_an_empty_exception_lifts_a_budget(backend): ...
async def test_naming_two_models_checks_the_total_once(backend): ...
async def test_a_limit_exception_leaves_the_budget_alone(backend): ...
async def test_prices_and_months_outlive_the_rules(backend): ...      # 601 s without the backend: rules_for gives [], known() still has them
async def test_prices_stay_when_the_backend_does_not_know_them(backend): ...   # prices null keeps the last ones
async def test_an_older_backend_sends_only_rules(backend): ...         # no budgets, prices, months: limits work, month() is None
def test_the_month_turns_without_the_backend(): ...                    # month(1798729199) == "2026-12", month(1798729200) == "2027-01"
```

- [ ] **Step 2:** `pytest tests/test_limit_rules.py`. Expected: import errors for the new names.
- [ ] **Step 3: Implement.** `_subjects` stays the one place that lists subjects and candidates, and yields `who` as well.
- [ ] **Step 4:** `pytest`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(gateway): keep budgets and prices beside the limits`.

### Task 5: What an answer costs

**Files:** Create `gateway/app/cost.py`, `gateway/tests/test_cost.py`. Modify `gateway/app/usage.py`, `gateway/tests/test_usage.py`.

**Interfaces:**
- Consumes: `Rules` (Task 4).
- Produces:
  - in `usage.py`: `expected(path, payload, per_file: int = 0) -> tuple[int, int]` (input, output), with `estimate` its sum; `usage_per_answer(payload) -> list[dict[str, int]]`; `StreamUsage.counts: dict[str, int]`, `.complete: bool` (the whole usage arrived), `.answered: bool` (a chat choice has its `finish_reason`), `.events: int`
  - `class Tokens(NamedTuple): input: int; output: int; cache_read: int; cache_write: int`
  - `tokens_of(path: str, usage: Mapping[str, int]) -> Tokens`
  - `Cost(model: str, deployment: str, nanos: int, tokens: Tokens)`, frozen
  - `cost_of(rules: Rules, path: str, names: Sequence[str], deployment: str, tokens: Tokens) -> Cost`

- [ ] **Step 1: Write the failing tests.**

```python
@pytest.mark.parametrize(("path", "usage", "tokens"), [
    ("chat/completions", {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 400}}, (600, 100, 400, 0)),
    ("chat/completions", {"prompt_tokens": 1000, "completion_tokens": 100, "cache_read_input_tokens": 400, "cache_creation_input_tokens": 50}, (550, 100, 400, 50)),
    ("responses", {"input_tokens": 1000, "output_tokens": 100, "input_tokens_details": {"cached_tokens": 400}}, (600, 100, 400, 0)),
    ("messages", {"input_tokens": 600, "output_tokens": 100, "cache_read_input_tokens": 400, "cache_creation_input_tokens": 50}, (600, 100, 400, 50)),
    ("embeddings", {"prompt_tokens": 7, "total_tokens": 7}, (7, 0, 0, 0))])
def test_the_four_kinds_of_tokens(path, usage, tokens): ...

# prices: a1 (model A) 1e-6, a2 (model A) 3e-6, b (model B) 9e-6 for input and output alike; 1,000 input tokens
@pytest.mark.parametrize(("path", "names", "deployment", "model", "nanos"), [
    ("chat/completions", ["A"], "a1", "A", 1_000_000),
    ("chat/completions", ["A", "B"], "b", "B", 9_000_000),        # the fallback answered and pays
    ("messages", ["A", "B"], "a1", "A", 9_000_000),               # LiteLLM names the one that failed
    ("chat/completions", ["A"], "", "A", 3_000_000),
    ("chat/completions", ["alias"], "a1", "alias", 1_000_000),
    ("chat/completions", ["A"], "added-just-now", "A", 3_000_000)])
def test_who_pays_and_how_much(path, names, deployment, model, nanos): ...

def test_a_price_below_a_nano_dollar_is_not_lost(): ...           # 1,000 cached tokens at 2.8e-9 cost 2,800 nanos
def test_a_model_without_a_price_is_recorded_with_its_tokens(): ...  # nanos 0, tokens kept
def test_an_image_or_a_file_is_expected_to_be_1000_tokens(): ...  # data URL, link, Anthropic source and file_id, each 1,000 with per_file=1000 and 0 without
def test_a_stream_says_when_its_answer_is_over(): ...             # "finish_reason": null does not count, "stop" does, split over two chunks too
```

- [ ] **Step 2:** `pytest tests/test_cost.py tests/test_usage.py`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** Round once per answer. Nested `cached_tokens` and `cache_creation_tokens` are read into the flat counts, and the total of a response must not change because of them. The stream looks for `finish_reason` with a regular expression, not by reading every event as JSON.
- [ ] **Step 4:** `pytest`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(gateway): work out what an answer costs`.

### Task 6: Checking budgets and adding costs in Redis

**Files:** Create `gateway/app/spend.py`, `gateway/tests/test_spend.py`. Modify `gateway/app/rate_limit.py`, `gateway/tests/test_rate_limit.py`.

**Interfaces:**
- Consumes: `Budget`, `subjects_of`, `known`, `_ask_backend` (Task 4), `Cost` (Task 5).
- Produces:
  - `async rate_limit.acquire(claims, budgets: Sequence[Budget] = (), month: str = "", *, skip_missing: bool = False) -> Reservation | Refusal | Spent | Missing | None`; `Spent(budget: Budget)`, `Missing(budgets: list[Budget])`
  - `async rate_limit.run(calls: list[tuple[str, list[str], list]]) -> list`: raises when Redis fails, reloads lost scripts
  - `spend.total_key(month, scope, subject, model) -> str` = `gwspent:{month}:{scope}:{subject}:{model}`
  - `spend.charge(key_hash: str, owner: tuple[str, str] | None, cost: Cost, month: str) -> asyncio.Future[None]`: done when the cost is in Redis or Redis failed once, never an exception
  - `async spend.load(month: str, budgets: Sequence[Budget]) -> None`
  - `async spend.close(seconds: float = 5) -> None`: waits for what is still on its way
  - Redis lists `gwspend:{part}`, part = first four hex digits of the key hash modulo 64; field = JSON array `[month, key_hash, user, team, model, deployment]`; value = `nanos requests input output cache_read cache_write`, separated by spaces

- [ ] **Step 1: Write the failing tests** against a real Redis.

```python
async def test_a_budget_blocks_when_it_is_reached(redis): ...          # total 49 of 50 passes, 50 of 50 gives Spent; $0 blocks at 0
async def test_a_refused_call_counts_for_no_limit(redis): ...          # no gwlimit key after Spent
async def test_missing_totals_are_named_before_anything_is_counted(redis): ...
async def test_a_total_that_cannot_be_loaded_lets_the_call_through(redis): ...   # skip_missing=True
async def test_a_cost_is_added_to_every_total_that_exists(redis): ...  # also after the budget was removed; a missing total stays missing
async def test_an_answer_that_got_lost_does_not_add_twice(redis, monkeypatch): ...
#   rate_limit.run performs the script and then raises TimeoutError once: total and list hold the cost once
async def test_costs_wait_while_redis_is_away(redis, monkeypatch): ... # 3 costs during the outage, all there afterwards, no caller waited for the retry
async def test_the_first_total_loaded_stays(redis): ...                # two loads with 10 and 12 leave 10; it expires a day after the month
async def test_1000_costs_at_once_are_all_there(redis): ...
async def test_a_stopping_gateway_sends_what_it_has(redis): ...        # charge(), then close(), then the cost is in Redis
```

- [ ] **Step 2:** `pytest tests/test_spend.py tests/test_rate_limit.py`. Expected: import error for `app.spend`.
- [ ] **Step 3: Implement.** Unsent costs are a dictionary by list, field and totals, so an outage takes memory per caller and not per call. One task sends up to 200 entries at a time and repeats a failed batch every second with the same number before it takes the next. `load` groups questions with `Batch(..., 1000)` and writes `SET ... NX EX`, up to a day after the month ends. The two scripts, measured on 2026-12-22 at 0.052 ms and 0.030 ms a call with three limits and six budgets:

```lua
-- ACQUIRE. KEYS: limit counters without the minute, then totals.
-- ARGV: number of limits, 1 to skip missing totals, four numbers per limit as today, then nanos per budget.
-- Returns {1, minute}, {0, limit, dimension, seconds left}, {2, missing budgets...} or {3, budget}.
local limits, budgets = tonumber(ARGV[1]), #KEYS - tonumber(ARGV[1])
if budgets > 0 then
  local spent, missing = redis.call('MGET', unpack(KEYS, limits + 1)), {2}
  for i, x in ipairs(spent) do
    if not x then missing[#missing + 1] = i
    elseif tonumber(x) >= tonumber(ARGV[2 + limits * 4 + i]) then return {3, i} end
  end
  if #missing > 1 and ARGV[2] == '0' then return missing end
end
-- ... then the limits exactly as today, with ARGV shifted by two and i running to `limits`

-- CHARGE. KEYS: gwcharged:{gateway}, then per cost its list and its totals.
-- ARGV: batch number, then per cost the number of totals, the field and six numbers.
local number = tonumber(ARGV[1])
if tonumber(redis.call('GET', KEYS[1]) or 0) >= number then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'EX', 86400)
local k, a = 2, 2
while k <= #KEYS do
  local totals, sums = tonumber(ARGV[a]), {}
  for x in string.gmatch(redis.call('HGET', KEYS[k], ARGV[a + 1]) or '0 0 0 0 0 0', '%d+') do sums[#sums + 1] = tonumber(x) end
  for i = 1, 6 do sums[i] = string.format('%.0f', sums[i] + tonumber(ARGV[a + 1 + i])) end
  redis.call('HSET', KEYS[k], ARGV[a + 1], table.concat(sums, ' '))
  for i, x in ipairs(redis.call('MGET', unpack(KEYS, k + 1, k + totals))) do
    if x then redis.call('INCRBY', KEYS[k + i], ARGV[a + 2]) end
  end
  k, a = k + 1 + totals, a + 8
end
return 1
```

- [ ] **Step 4:** `pytest`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(gateway): check budgets with the limits, and add each cost once`.

### Task 7: From Redis to the ledger

**Files:** Create `gateway/app/ledger.py`, `gateway/tests/test_ledger.py`. Modify `gateway/app/main.py`, `gateway/app/limit_rules.py` (`_ask_backend` takes `timeout` and whether a failure pauses the other questions).

**Interfaces:**
- Consumes: the lists of Task 6, `POST /api/external/spend` (Task 2).
- Produces: `async ledger.hand_over(part: int) -> None` (everything overdue, then this part), `async ledger.run() -> None` (one part every 60/64 seconds, forever). The application starts `run` when `rate_limit.is_enabled()`, and on shutdown cancels it, waits for `metering`'s background tasks and calls `spend.close()`.

- [ ] **Step 1: Write the failing tests** against a real Redis and the played backend.

```python
async def test_a_list_is_written_and_goes_away(redis, backend): ...
async def test_two_gateways_write_a_list_once(redis, backend): ...            # gather(hand_over(3), hand_over(3)) leaves one entry in backend.written
async def test_a_lost_answer_repeats_the_same_number(redis, backend): ...     # backend writes, then times out: the next try has the same id
async def test_a_gateway_that_died_is_taken_over_after_30_seconds(redis, backend): ...   # not after 29
async def test_costs_that_arrive_meanwhile_are_kept(redis, backend): ...      # charged between claim and answer: in the next list
async def test_no_more_than_64_lists_wait(redis, backend): ...                # backend away, 70 parts due: 64 claimed, the rest still open
async def test_a_failing_ledger_leaves_the_limits_on(redis, backend): ...     # spend answers 500: a new key still gets its owner and its limit
async def test_the_loop_goes_on_after_any_error(redis, backend, monkeypatch): ...
```

- [ ] **Step 2:** `pytest tests/test_ledger.py`. Expected: import error for `app.ledger`.
- [ ] **Step 3: Implement.** The part is `int(time.time() / (60 / 64)) % 64`, so gateways agree without talking. Sending may take 30 seconds. After the backend answered, `DEL` and `ZREM` go in one transaction. The number the backend gets is the unique end of the claimed name.

```lua
-- CLAIM. KEYS: gwspend:claimed, gwspend:{part}, gwspend:turn:{part}.
-- ARGV: gwspend:claimed:{new unique number}, 30, 50, 64.
local now = tonumber(redis.call('TIME')[1])
local old = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', now - tonumber(ARGV[2]), 'LIMIT', 0, 1)[1]
if old then
  redis.call('ZADD', KEYS[1], now, old)
  return old
end
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[4]) or redis.call('EXISTS', KEYS[2]) == 0
  or not redis.call('SET', KEYS[3], 1, 'NX', 'EX', ARGV[3]) then return false end
redis.call('RENAME', KEYS[2], ARGV[1])
redis.call('ZADD', KEYS[1], now, ARGV[1])
return ARGV[1]
```

- [ ] **Step 4:** `pytest`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(gateway): write what was spent to the portal once a minute`.

### Task 8: Budgets on every request

**Files:** Create `gateway/tests/test_proxy_budgets.py`, `gateway/tests/conftest.py`. Modify `gateway/app/metering.py`, `gateway/app/proxy.py`, `gateway/tests/test_proxy_limits.py`.

**Interfaces:**
- Consumes: Tasks 4 to 6.
- Produces: `Meter.settle(content: bytes | None = None, deployment: str = "")`, `Meter.stream_ended(usage, complete: bool, deployment: str)`. `deployment` is the header `x-litellm-model-id`. A `Meter` exists for every request with a key and a model once the feature is on.

- [ ] **Step 1: Move** `Upstreams`, `call` and the fixtures `upstreams` and `redis` of `test_proxy_limits.py` to `limit_state.py` and `conftest.py`. `pytest` still passes.
- [ ] **Step 2: Write the failing tests** in `test_proxy_budgets.py`.

```python
async def test_personal_and_team_keys_have_their_own_budget(upstreams, redis):
    # glm-5: $50 per user, $80 per team member. Ledger: $55 with personal keys, $40 in team-x
    blocked = await call(body=GLM, headers=bearer("sk-personal-1"))
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "budget_exceeded"
    assert blocked.json()["error"]["message"] == (
        "Budget reached for model glm-5: $50.00 per month per user (personal keys). It starts again on 2027-01-01.")
    assert blocked.headers["x-should-retry"] == "false" and "retry-after" not in blocked.headers
    assert (await call(body=GLM, headers=bearer("sk-team-x"))).status_code == 200
    assert (await call(body=OTHER, headers=bearer("sk-personal-1"))).status_code == 200

async def test_the_answer_that_reaches_the_budget_is_the_last(upstreams, redis): ...
async def test_all_models_together_have_a_budget_too(upstreams, redis): ...       # message "Budget reached for all models: ..."
async def test_a_blocked_call_uses_no_rpm(upstreams, redis): ...
async def test_a_fallback_is_paid_once_by_the_model_that_answered(upstreams, redis): ...
async def test_every_answer_to_a_comma_list_is_paid_by_its_model(upstreams, redis): ...
async def test_a_failed_request_costs_nothing(upstreams, redis): ...              # 400, 500, a refused connection, a stream with status 500
async def test_a_model_without_rules_is_recorded(upstreams, redis): ...
async def test_a_stream_counts_without_the_client_noticing(upstreams, redis): ... # include_usage is sent upstream, the extra chunk is taken out
async def test_hanging_up_after_the_answer_counts_the_real_tokens(upstreams, redis): ...
#   the usage comes 0.3 s after finish_reason, the client leaves before it; the client's side ends at once
async def test_hanging_up_in_the_middle_counts_what_was_sent(upstreams, redis): ...   # 40 of 100 pieces: input by length, output 40
async def test_a_stream_that_never_said_its_usage_is_estimated(upstreams, redis): ...
async def test_a_background_response_costs_what_was_expected(upstreams, redis): ...
async def test_an_answer_that_ends_in_the_next_month_counts_there(upstreams, redis): ...
async def test_a_key_nobody_knows_yet_is_recorded_without_an_owner(upstreams, redis): ...
async def test_spend_goes_on_after_redis_was_emptied(upstreams, redis): ...
#   ledger has $49 of $50; FLUSHALL while a $2 answer runs; the total becomes $49 and not $2
```

- [ ] **Step 3:** `pytest tests/test_proxy_budgets.py`. Expected: every test fails.
- [ ] **Step 4: Implement.** `admit` asks for limits, budgets and the owner together. On `Missing` it loads the totals and asks once more with `skip_missing=True`. The month is read when the answer ends. The meter keeps the expected tokens (`per_file=1000`), not the payload. An answer that did not stream waits for its cost to be in Redis before it returns, so that the next call sees it. Once a chat stream is `answered`, each further chunk is read in a task behind `asyncio.shield`: when the client leaves, reading goes on beside the response for up to 2 seconds, then the cost counts and the connection closes. Before that point a chunk is read directly, because a task per chunk costs too much. Without complete usage, input is the reported number or the expected one, and output is the larger of the reported number and `events`.
- [ ] **Step 5:** Two older tests now expect the opposite and change with the reason in their names: a chat stream with only an RPM limit gets `include_usage` too, and a model without rules is recorded but still not counted for any limit. `test_without_redis_nothing_changes` stays as it is.
- [ ] **Step 6:** `pytest` and `ruff check .`. Expected: all pass.
- [ ] **Step 7:** Commit `feat(gateway): enforce monthly budgets`.

### Task 9: Admin screens

**Files:** Create `frontend/src/lib/model-budgets.ts`, `frontend/src/hooks/use-model-budgets.ts`, `frontend/src/components/subject-fields.tsx`, `frontend/src/components/model-budgets.tsx`, `frontend/tests/model-budgets.test.mjs`. Modify `frontend/src/components/model-rate-limits.tsx`, `frontend/src/app/(app)/admin/models/detail/[...modelName]/page.tsx`, `frontend/src/components/budgets-management.tsx`, `frontend/src/app/(app)/admin/users/[userId]/page.tsx`, `frontend/src/app/(app)/admin/teams/[teamId]/page.tsx`, `frontend/messages/ko.json`, `frontend/messages/en.json`.

**Interfaces:**
- Consumes: the admin routes of Task 3; `changeableSubject`, `ownsRule`, `replaced`, `RateLimitPage`, `RateLimitSubject` from `lib/model-rate-limits.ts`.
- Produces:
  - `parseMoney(text: string): number | null | undefined` (null is unlimited, undefined is no amount), `money(value: number): string`, types `ModelBudget`, `BudgetSubject`, `BudgetRow`
  - `useModelBudgets(model)`, `useAppliedBudgets(page)`, `useMyBudgets(teamId?)`, `useSaveBudget()`, `useDeleteBudget()`
  - `SubjectFields`: the scope, team, person and key inputs taken out of `ExceptionDialog`, used by both dialogs
  - `ModelBudgets({ model })` for one model or `*`, `AppliedBudgets({ page, teams, keys })`
  - Messages in the namespace `modelBudgets`

- [ ] **Step 1: Write the failing tests.**

```js
test("an amount is dollars with at most two decimals, empty means unlimited", () => {
  assert.equal(parseMoney(""), null);
  assert.equal(parseMoney("$1,000.50"), 1000.5);
  assert.equal(parseMoney("0"), 0);
  for (const bad of ["-1", "1.234", "abc", "1e3", "10000000000"]) assert.equal(parseMoney(bad), undefined, bad);
});
test("a small amount does not look like nothing", () => {
  assert.equal(money(32.1), "$32.10");
  assert.equal(money(0), "$0.00");
  assert.equal(money(0.001), "<$0.01");
});
```

- [ ] **Step 2:** `node --test tests/model-budgets.test.mjs`. Expected: file not found.
- [ ] **Step 3: Take `SubjectFields` out** of `ExceptionDialog` without changing what the dialog does. `npx tsc --noEmit` and `npx eslint src` pass.
- [ ] **Step 4: Build the screens** as sketched in the spec under "화면". On a model's "한도" tab the headings are "속도 한도" and "예산". Defaults are named "개인마다", "팀의 유저마다", "키마다", "팀마다", an empty amount shows "제한 없음". A model whose connections all have price 0 or none shows "가격이 없어 사용액이 쌓이지 않습니다". `/admin/finance` gets the card for `*` titled "모든 모델 합계 예산" on top, and its present table the heading "LiteLLM 예산". User and team detail get `AppliedBudgets` under their rate limits, with spend beside each budget.
- [ ] **Step 5:** `node --test tests/*.test.mjs`, `npx tsc --noEmit`, `npx eslint src`. Expected: all pass. Open the four screens in the preview at desktop and phone width: set a default, add an exception for a person, a team and a key, change it, remove it.
- [ ] **Step 6:** Commit `feat(frontend): set budgets per model and over all models`.

### Task 10: What a user sees

**Files:** Modify `frontend/src/components/model-budgets.tsx`, `frontend/src/components/model-rate-limits.tsx`, `frontend/src/components/personal-detail.tsx`, `frontend/src/components/team-detail.tsx`, `frontend/src/app/(app)/keys/page.tsx`, `frontend/messages/ko.json`, `frontend/messages/en.json`, `frontend/tests/model-budgets.test.mjs`.

**Interfaces:**
- Consumes: `useMyBudgets`, `money`, `BudgetSubject` (Task 9), `KeyLimitsRow`, `useKeyLimits`, `LimitsCard`.
- Produces: `MyBudgets()`, `TeamBudgets({ teamId })`; `KeyLimitsRow` shows a key's budgets in the same grid; `hasBudget(subject?: BudgetSubject): boolean`.

- [ ] **Step 1: Write the failing test** `a subject with only unlimited rules has no budget to show` for `hasBudget`.
- [ ] **Step 2:** `node --test tests/model-budgets.test.mjs`. Expected: FAIL, `hasBudget` is not exported.
- [ ] **Step 3: Implement.** Each kind only on its own menu:
  - 개인 > 개요: the subject `user`. Columns "이번 달 사용액" and "예산", hint "내 개인 키의 사용액만 더합니다. 1월 1일에 새로 시작합니다." with the date from `starts_again`.
  - 팀 > 개요: columns "팀 전체 키" and "이 팀의 내 키", each `$12.00 / $20.00`.
  - 내 전체 키, 개인 > 내 키, 팀 > 내 키: a budget column beside TPM and RPM under each key.
  - The row "모든 모델 합계" is first and bold. No table without a budget. Every screen says that spend can be a minute late.
  - The present budget cards follow decision 7.
- [ ] **Step 4:** The checks of Task 9 step 5, and in the preview as a user: with and without budgets, both budget systems at once, a phone width of 375, English.
- [ ] **Step 5:** Commit `feat(frontend): show users their budgets and what they spent`.

### Task 11: Comparing with LiteLLM, and operating it

**Files:** Create `backend/app/jobs/compare_spend.py`, `backend/tests/test_compare_spend.py`. Modify `docs/gateway-model-limits.md`, `docker-compose.yml`, `deploy/kustomize/components/gateway-redis/deployment.yaml`, `docs/superpowers/specs/2026-12-22-gateway-budgets-design.md`.

**Interfaces:**
- Produces: `python -m app.jobs.compare_spend start FILE` keeps the time and the ledger per key and deployment. `python -m app.jobs.compare_spend end FILE` prints what each side added since. `differences(before, after, litellm) -> list[Difference]`, largest first, only those above $0.01 and 1%.

- [ ] **Step 1: Write the failing tests** `test_equal_amounts_print_nothing`, `test_a_difference_names_the_key_and_the_deployment`, `test_calls_that_went_around_the_gateway_show_up`.
- [ ] **Step 2:** `pytest tests/test_compare_spend.py`. Expected: import error.
- [ ] **Step 3: Implement.** LiteLLM's side is `sum(spend)` of `"LiteLLM_SpendLogs"` by `api_key` and `model_id` with `"endTime"` between the two moments, and `"startTime"` no more than an hour earlier so that its index serves. Read only.
- [ ] **Step 4:** Redis: `--maxmemory 512mb` in both places, memory limit `640Mi` and request `128Mi` in Kubernetes. `docs/gateway-model-limits.md` gets: setting budgets, how money is counted, what happens in an outage, the first month (record only, compare, budgets from the 1st), when one Redis is not enough, and the known limits of the spec. Write it in plain Korean like the rest of the file.
- [ ] **Step 5:** `pytest tests/test_compare_spend.py` passes. `kubectl kustomize deploy/kustomize/overlays/prd` still renders.
- [ ] **Step 6:** Commit `feat: compare the gateway's spend with LiteLLM's`.

### Task 12: Load, whole flow and review

**Files:** Modify `docs/gateway-model-limits.md` and the spec with the measured numbers. Scripts stay out of the repository.

- [ ] **Step 1: Whole flow** with throwaway LiteLLM 1.102.0, gateway, backend, Redis and PostgreSQL and a played model server. For chat, messages, responses (plain and streaming) and embeddings, with cached input, two deployments of one name with different prices, a price window that is open now, and a fallback: the ledger equals LiteLLM's `SpendLogs` to the nano-dollar. Differences the spec allows (a fallback in Messages, broken streams) are named. `compare_spend` reports the same.
- [ ] **Step 2: Failures** in the same setup: stop Redis for 20 seconds, stop the backend for longer than rules may be used (the starter of the test gateway sets `_RULES_MAX_AGE` to 20 seconds), and kill a gateway between claim and write, each under calls. Afterwards the ledger holds every finished answer once. Emptying Redis may lose at most the last minute, and no total starts at 0.
- [ ] **Step 3: Load** for 100,000 users with three limits and six budgets each: cost per call in Redis and in the gateway, calls that passed without being checked (0), costs that never reached the ledger (0), time to write a minute. Each run takes about a minute.
- [ ] **Step 4:** Full suites side by side: gateway, backend without `tests/e2e`, frontend `node --test`, `tsc`, `eslint`, and `next build --webpack` in a copy.
- [ ] **Step 5:** Review of the whole branch by a fresh reviewer with this plan's Review Focus. Fix what is important, each fix with a test that failed first.
- [ ] **Step 6:** Remove what was started for the checks. Commit `docs: measured numbers for budgets`.
