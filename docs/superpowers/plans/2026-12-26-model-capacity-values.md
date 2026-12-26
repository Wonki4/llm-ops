# Finding the TPM and RPM a Model Can Take: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A super admin sees, per model, the largest RPM, input TPM and output TPM its server took while the first token came in time, and saves the values the later blocking feature will use.

**Architecture:** A worker loop adds up LiteLLM's request log per model and minute, one hour at a time, into a portal table. A pure function turns those minutes into a proposal or a reason why there is none. One admin API and one tab on the model's page show it next to the measured capacity. The gateway does not change.

**Tech Stack:** Python 3.11 (FastAPI, SQLAlchemy async, Alembic, PostgreSQL), Next.js 16 with next-intl and TanStack Query, own SVG.

**Spec:** `docs/superpowers/specs/2026-12-25-model-capacity-values-design.md`

## Global Constraints

- Nothing blocks a request. The screen says "아직 요청을 막지 않습니다". The gateway and its rule tables are not touched.
- Super admins only. All API error messages in English.
- Opening the screen never reads `LiteLLM_SpendLogs`. Only the worker does.
- `backend/app/api/model_demand.py`, `backend/app/services/deployment_capacity.py` and every `capacity_*.py` belong to another open branch: import from them, do not edit. In `frontend/messages/*.json` only add a group, and keep the keys of `ko` and `en` equal.
- Targets: 1, 2, 3, 5, 10, 20, 30, 60 seconds, 5 at first. Periods: 1, 3, 7, 14, 30 days, 14 at first.
- Words on screen: "최고 관리자", "무제한". Never "속도 한도". Columns: RPM, 입력 TPM, 출력 TPM.
- No new library. Code runs on Python 3.11.
- Tests with a database use a throwaway PostgreSQL (`RATE_LIMIT_TEST_DATABASE_URL`), never the user's.

## Review Focus

1. A caller sends a model name longer than the column and the server answers 503. The hour is still collected and the name is left out. Pinned in Task 2.
2. The database session is not in UTC. A call at 09:59 UTC still counts for the minute 09:59 UTC. Pinned in Task 2.
3. The worker was off for longer than records are kept. It goes on from 30 days ago, and neither waits nor starts over. Pinned in Task 2.
4. A second name is routed to the same server after the value was saved. Opening it shows the saved value, not an empty form. Pinned in Task 3.
5. Someone types letters or 0 as a value. Nothing is saved, the cell turns red, and the bars and sentences stay. Pinned in Task 4.

---

### Task 1: The calculation

**Files:**
- Create: `backend/app/services/model_load.py`
- Test: `backend/tests/test_model_load.py`

**Interfaces:**
- Produces:

```python
TARGETS = (1, 2, 3, 5, 10, 20, 30, 60)
RATES = ("rpm", "input_tpm", "output_tpm")

class Minute(NamedTuple):
    at: datetime; requests: int; input_tokens: int; output_tokens: int
    known: int       # calls whose time to the first token is known
    late: int        # of those, later than the target
    unanswered: int  # the server gave no answer

class Gap(NamedTuple):
    rate: str; held: int; slow_at: int

class Recorded(NamedTuple):
    state: str       # none | few_records | mostly_slow | slow_while_quiet | never_busy | gap | proposed
    minutes: int     # that can be judged
    rates: tuple[int, int, int] | None = None   # with never_busy, gap and proposed
    gap: Gap | None = None                      # with gap

class WhatIf(NamedTuple):
    requests: int; refused: int; spells: int; over: int

class Hour(NamedTuple):
    at: datetime; rpm: int; input_tpm: int; output_tpm: int; slow: bool

def can_be_judged(minute: Minute) -> bool
def is_slow(minute: Minute) -> bool             # False for a minute that cannot be judged
def recorded(minutes: Sequence[Minute]) -> Recorded
def what_if(minutes: Sequence[Minute], limits: tuple[int | None, int | None, int | None]) -> WhatIf
def by_hour(minutes: Sequence[Minute]) -> list[Hour]
```

All take minutes in the order of time. Minutes without calls are not in the list.

- [ ] **Step 1: Write the failing tests**

`minute(i, requests, known=None, late=0, unanswered=0, size=100)` builds minute `i` after 2026-12-01 00:00 UTC with `requests * size` input and `requests * size // 2` output tokens, `known` being all answered calls unless given.

```python
@pytest.mark.parametrize(("requests", "known", "judged"), [(900, 4, False), (900, 5, True), (8, 4, True), (9, 4, False), (1, 0, False), (1, 1, True)])
def test_a_minute_is_judged_from_five_calls_or_half_of_them(...)

@pytest.mark.parametrize(("known", "late", "unanswered", "slow"), [(2, 2, 0, False), (30, 3, 0, False), (29, 3, 0, True), (0, 0, 3, True), (27, 0, 3, False), (26, 0, 3, True)])
def test_a_minute_is_slow_from_three_calls_and_more_than_a_tenth(...)

GOOD = [minute(i, i + 1) for i in range(1000)]            # 1 to 1000 RPM, none slow
def slow_at(rpm, count, start=2000): ...                   # `count` minutes, every call late

def test_the_99th_percent_point_is_proposed():
    assert recorded(GOOD + slow_at(1000, 10)) == Recorded("proposed", 1010, (990, 99_000, 49_500))
def test_nine_busy_slow_minutes_are_too_few():
    assert recorded(GOOD + slow_at(1000, 9)) == Recorded("never_busy", 1009, (991, 99_100, 49_550))
def test_slow_only_far_above_what_was_held():
    assert recorded(GOOD + slow_at(1485, 10)).state == "proposed"
    assert recorded(GOOD + slow_at(1486, 10)) == Recorded("gap", 1010, (990, 99_000, 49_500), Gap("rpm", 990, 1486))
def test_the_gap_names_the_measure_that_is_farthest():     # 500 calls of 1000 input tokens: 5.05 times the input
    assert recorded(GOOD + [slow minutes of 500 calls, size=1000] * 10).gap.rate == "input_tpm"
def test_slow_while_quiet():                               # ten slow minutes of 5 calls
    assert recorded(GOOD + slow_at(5, 10)) == Recorded("slow_while_quiet", 1010)
def test_more_than_half_slow():                            # 31 of 61 slow, then 30 of 61
def test_an_hour_is_the_least():                           # 59 judged minutes: few_records with 59; 60: not
def test_minutes_that_cannot_be_judged_change_nothing():   # 500 more minutes of 5000 calls with 4 known
def test_no_minutes():  assert recorded([]) == Recorded("none", 0)

def test_what_would_have_been_refused():
    assert what_if([minute(0, 900)], (600, None, None))[:2] == (900, 300)
    assert what_if([minute(0, 900)], (600, 30_000, None)).refused == 600   # 90,000 input tokens: two thirds
    assert what_if([minute(0, 900)], (None, None, None)).refused == 0
def test_slow_minutes_within_three_are_one_spell():        # slow at 10, 13, 17: 2 spells
def test_a_spell_counts_when_the_value_was_passed_up_to_five_minutes_before():
    # one slow minute at 10; over the value at 5: over == 1. at 4: over == 0. at 11: over == 0
def test_the_busiest_minute_of_each_hour():                # each measure on its own, slow if any minute was slow

def test_a_server_whose_capacity_is_known():
    # A queue in front of 64 places, chat of 512 input and 256 output tokens, one day of 0.2 to 1.3 times the capacity.
    # proposed, and each of the three rates within 90% to 110% of the capacity.
def test_a_server_that_is_never_busy():                    # 0.1 to 0.5 times: never_busy
```

The queue is the one the spec's table was made with: places in a heap, a service time of `input * (1 - cached) / 20_000 + output * 0.02` seconds with both sizes spread by `lognormvariate(0, 0.5)`, calls by `expovariate`, late when the first token takes more than 5 seconds. It lives in the test file.

- [ ] **Step 2: Run** `pytest tests/test_model_load.py`. Expected: import error for `app.services.model_load`.
- [ ] **Step 3: Implement.** Rules with exact values, for every measure on its own: good = judged and not slow; `value[k]` = item `ceil(0.99 * n) - 1` of the good minutes in ascending order; a slow minute is busy when in one measure at least 90% of the good minutes had as much or less; state in this order: `none`, `few_records` below 60 judged minutes, `mostly_slow` above half, then with fewer than 10 busy ones `slow_while_quiet` from 10 slow minutes and otherwise `never_busy` with the 10th highest good minute of each measure, then `gap` when the middle one of the busy minutes, ordered by their largest `measure / value`, is above 1.5, else `proposed`. A value of 0 is left out of the division. `what_if`: a minute over a limit loses `requests * (1 - limit / measure)`, the largest of the three; the sum is rounded.
- [ ] **Step 4: Run** the file again. Expected: all pass, the two server tests in under 5 seconds together.
- [ ] **Step 5: Commit** `feat(limits): work out what a model can take from its minutes`.

---

### Task 2: One row per model and minute

**Files:**
- Create: `backend/app/db/models/custom_model_capacity.py`, `backend/migrations/versions/079_model_capacity.py`, `backend/app/services/model_minutes.py`, `backend/app/jobs/collect_model_minutes.py`
- Modify: `backend/app/db/models/__init__.py`, `backend/app/worker.py`, `backend/tests/conftest.py` (the two tables in the `db` fixture)
- Test: `backend/tests/test_collect_model_minutes.py`

**Interfaces:**
- Consumes: `TARGETS`, `Minute` of Task 1.
- Produces:

```python
class CustomModelMinute(CustomBase):    # custom_model_minute, primary key (model, minute), index on minute
    model: String(256); minute: DateTime(timezone=True)
    requests, input_tokens, output_tokens: BigInteger
    known, unanswered: Integer; late: ARRAY(Integer)   # late: one number per TARGETS

class CustomModelCapacity(CustomBase):  # custom_model_capacity, primary key model
    model: String(256); rpm, input_tpm, output_tpm: BigInteger | None; first_token: Integer
    updated_by: String(256) | None; updated_at: DateTime(timezone=True)

# app/services/model_minutes.py
async def collected_until(db: AsyncSession) -> datetime | None
async def read_minutes(db: AsyncSession, names: list[str], start: datetime, end: datetime, target: int) -> list[Minute]

# app/jobs/collect_model_minutes.py
async def collect_next_hour(db: AsyncSession, litellm_db: AsyncSession, now: datetime, pause: float = 1) -> bool
async def collect_minutes_loop() -> None
```

- [ ] **Step 1: Write the failing tests** with a temporary `"LiteLLM_SpendLogs"` that has the columns read: `"startTime"`, `"endTime"`, `"completionStartTime"` (all `timestamp(3)`), `model_group`, `status`, `cache_hit` (text), `prompt_tokens`, `completion_tokens` (integer), `metadata` (jsonb).

```python
@pytest.mark.parametrize(("call", "counted"), [   # counted: requests, known, unanswered, late; None: no row
    (stream(first=4), (1, 1, 0, [1, 1, 1, 0, 0, 0, 0, 0])),
    (stream(first=5), (1, 1, 0, [1, 1, 1, 0, 0, 0, 0, 0])),        # 5 seconds are not later than 5
    (whole_answer(), (1, 0, 0, [0] * 8)),                          # the first token is the end
    (no_first_token(), (1, 0, 0, [0] * 8)),
    (failed("408", "Timeout"), (1, 0, 1, [0] * 8)),  # also 502, 503, 504
    (failed("500", "APIConnectionError"), (1, 0, 1, [0] * 8)),
    (failed("", "RouterRateLimitError"), (1, 0, 1, [0] * 8)),
    (failed("500", "InternalServerError"), (1, 0, 0, [0] * 8)),
    (failed("429", "RateLimitError"), None),         # also 400, 401, 404, and no code at all
    (from_cache(), None), (stream(model=""), None), (stream(model=None), None), (stream(model="x" * 257), None),
])
async def test_what_counts(db, logs, call, counted)

async def test_calls_are_added_up_by_the_minute_they_started()      # tokens too; ended an hour later, still that minute
async def test_a_session_in_another_time_zone()                     # SET LOCAL TIME ZONE 'Asia/Seoul'
async def test_the_first_time_it_goes_back_fourteen_days()          # now 15:30: the first hour starts at 15:00 14 days ago
async def test_an_hour_is_read_once_it_is_over_for_an_hour()        # until 13:00, now 14:59 -> False, 15:00 -> True, then until 14:00
async def test_the_same_hour_twice_gives_the_same()                 # marker set back, rows equal
async def test_after_a_long_break_it_goes_on_thirty_days_ago()
async def test_rows_older_than_thirty_days_go_away()
async def test_only_one_works_at_a_time()                           # another connection holds the lock -> False, nothing written
async def test_a_missing_log_table_is_told_and_tried_again()        # one turn: a warning, no exception, five minutes until the next
async def test_names_are_added_up_when_read()                       # read_minutes for two names, target 3 picks the third number
```

- [ ] **Step 2: Run** them. Expected: import error.
- [ ] **Step 3: Implement the tables and the migration** `079_model_capacity`, `down_revision = "078_budget_periods"`.
- [ ] **Step 4: Implement the job.** The marker is the row `model_minutes_until` of `custom_portal_settings`, an ISO time in UTC up to which every hour is in. Next hour: the marker, or `now - 14 days` cut to the hour without one, never earlier than `now - 30 days`. It is read when `hour + 2 hours <= now`. In one transaction of the portal: `pg_try_advisory_xact_lock(hashtextextended('portal.model_minutes', 0))`, six reads of 10 minutes each with `SET LOCAL statement_timeout = '60s'` and a pause between, the hour's rows replaced, rows older than 30 days deleted, the marker moved. Each read ends its own transaction on LiteLLM's database. The loop waits 20 seconds after an hour it collected and 5 minutes otherwise. A failure is a log line with the kind of error.
- [ ] **Step 5: Run** the file, then `alembic upgrade head`, `downgrade 078_budget_periods` and `upgrade head` on an empty throwaway database, and compare the tables with the models. Expected: all pass, no difference.
- [ ] **Step 6: Add the loop to** `app/worker.py`. **Commit** `feat(limits): add up LiteLLM's request log per model and minute`.

---

### Task 3: The API

**Files:**
- Create: `backend/app/api/model_capacity.py`
- Modify: `backend/app/main.py`
- Test: `backend/tests/test_model_capacity_api.py`

**Interfaces:**
- Consumes: Tasks 1 and 2, `capacities(db, litellm, offset=0) -> (items, next_offset)` of `app.api.model_demand`.
- Produces:

```
GET /api/admin/model-capacity?model=&days=14&first_token=
  {"names": [str], "partly_shared": [str], "names_known": bool,
   "stored": {"rpm", "input_tpm", "output_tpm", "first_token", "updated_by", "updated_at"} | null,
   "measured": {"run_id", "measured_at", "rates": {rpm, input_tpm, output_tpm},
                "scaling": {"measured_replicas", "replicas"} | null} | null,
   "until": iso | null, "days": int, "first_token": int,
   "recorded": {"state", "minutes", "rates": {...} | null, "gap": {"rate", "held", "slow_at"} | null},
   "hours": [{"at", "rpm", "input_tpm", "output_tpm", "slow"}]}
GET /api/admin/model-capacity/what-if?name=&name=&days=&first_token=&rpm=&input_tpm=&output_tpm=
  {"requests", "refused", "spells", "over"}
PUT /api/admin/model-capacity?model=   {"rpm", "input_tpm", "output_tpm", "first_token"}
  {"names": [str], "stored": {...} | null}
```

The what-if is an address of its own because the screen asks again at every change of a value, and the rest asks LiteLLM and reads the validation runs.

- [ ] **Step 1: Write the failing tests** against the real database with `get_model_info` mocked.

```python
async def test_only_a_super_admin()                                   # 403 for the three calls
async def test_a_model_without_records()                              # state none, until null, names [model], hours []
async def test_names_on_the_same_server_count_and_are_saved_together()# "org/a" and "b" with and without a trailing slash, both rows
async def test_a_name_that_shares_a_part_is_told_and_not_added()      # "mix" on this server and another -> partly_shared
async def test_another_model_on_the_same_address_is_another_server()
async def test_models_without_an_address_stand_alone()
async def test_a_name_added_later_shows_the_saved_value()
async def test_without_litellm_the_records_show_and_nothing_is_saved()# names_known false, measured null; PUT 502, table unchanged
async def test_three_empty_values_remove_the_rows()
async def test_the_measured_value_is_a_fifth_lower_and_may_be_on_a_later_page()  # 660.9 -> 528; scaling passed on
async def test_a_failure_of_the_measured_value_leaves_the_rest()
async def test_the_saved_target_is_used_until_another_is_asked()
async def test_the_period_ends_with_what_was_collected()              # days=1: only the last 24 hours before `until`
async def test_what_if()                                              # 900 calls, rpm=600 -> requests 900, refused 300
@pytest.mark.parametrize(...)  # first_token 4, days 2, rpm 0, rpm 1e12 -> 422
```

- [ ] **Step 2: Run** them. Expected: 404 instead of the wanted codes.
- [ ] **Step 3: Implement.** Servers of a name: the set of `(api_base without trailing slash, litellm_params.model)`; a connection without an address counts as a server of that name alone. Same names: equal sets. Partly shared: any other name with a common server. `stored`: the row changed last among the names. Values: 1 to 999,999,999,999 or null. The 20%: `max(1, floor(rate * 0.8))`, rounded to six places before the floor.
- [ ] **Step 4: Run** the file and the whole backend suite. Expected: the known 19 failures only.
- [ ] **Step 5: Measure** `GET` with 30 days of one model (43,200 rows). Expected: under half a second.
- [ ] **Step 6: Commit** `feat(limits): tell a super admin what a model can take`.

---

### Task 4: The tab

**Files:**
- Create: `frontend/src/lib/model-capacity.ts`, `frontend/src/hooks/use-model-capacity.ts`, `frontend/src/components/model-capacity.tsx`
- Modify: `frontend/src/app/(app)/admin/models/detail/[...modelName]/page.tsx` (tab `capacity` after `assignments`), `frontend/messages/ko.json`, `frontend/messages/en.json` (`portalModels.capacity` = "TPM, RPM", group `modelCapacity`)
- Test: `frontend/tests/model-capacity.test.mjs`

**Interfaces:**
- Consumes: the API of Task 3, `parseLimit` of `lib/model-rate-limits.ts`.
- Produces:

```ts
export const RATES = ["rpm", "input_tpm", "output_tpm"] as const; export type Rate = (typeof RATES)[number];
export type Rates = Record<Rate, number | null>; export type Draft = Record<Rate, string>;
export function draftOf(rates: Rates | null): Draft                  // 307200 -> "307,200"; null and 0 -> ""
export function badCells(draft: Draft): Rate[]
export function limitsOf(draft: Draft): Rates | null                 // null while a cell is bad
export function whatIfPath(names: string[], days: number, firstToken: number, limits: Rates | null): string | null  // null without a value
export function barsOf(hours: CapacityHour[], rate: Rate, start: number, end: number): { at: number; x: number; width: number; value: number; slow: boolean }[]
export function chartTop(bars: { value: number }[], limit: number | null): number   // a round number at or above both
export function ModelCapacity({ modelName }: { modelName: string }): JSX.Element
```

- [ ] **Step 1: Write the failing tests** for the functions above: the draft of a stored row and of `null`; "12,000" and " 600 " read as numbers, "abc", "0", "1.5" bad; no path without a value and with a bad cell; two names twice in the path and encoded; a bar per hour at its place with a width of one hour; the top is 1000 for 619 and 5,000,000 for 3,599,240, and stands above a limit higher than every bar.
- [ ] **Step 2: Run** `node --test tests/model-capacity.test.mjs`. Expected: the file is missing.
- [ ] **Step 3: Implement the functions, the hooks and the tab** as sketched in the spec. Exact copy is in the spec's screen section. The form starts from `stored`. **채우기** copies a row into the form, saving is separate. Changing the target or the period does not touch what was typed. The what-if waits 300 ms after typing and keeps the last answer while the next one comes. A line says so when `until` is more than three hours ago. The chart shows one measure at a time, chosen by three buttons.
- [ ] **Step 4: Run** the frontend tests, `npx tsc --noEmit` and `npx eslint` on the changed files. Expected: clean.
- [ ] **Step 5: Commit** `feat(portal): show what a model can take on its own tab`.

---

### Task 5: Guide and the whole thing in a browser

**Files:**
- Modify: `docs/gateway-model-limits.md` (a section "모델이 받을 수 있는 값을 찾기": where it is, that it blocks nothing, what the worker reads and when, what to check when there are no records)

- [ ] **Step 1:** Write the section.
- [ ] **Step 2:** On a copy of the trial (own database, own ports), fill `custom_model_minute` with minutes of the made-up server for each of the six states, and one model through the real log of LiteLLM. Walk the tab in a browser: six states, **채우기** saves nothing, changing a value changes the sentences and the line, saving and coming back, two names on one server, a bad value, LiteLLM down, a phone of 390 pixels without sideways scrolling, no error in the console.
- [ ] **Step 3:** Whole backend, gateway and frontend tests. Expected: only the known failures.
- [ ] **Step 4: Commit** `docs(limits): say how to find what a model can take`.
