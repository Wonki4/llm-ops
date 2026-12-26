# TPM and RPM per Replica, without Cached Tokens: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The TPM, RPM tab finds and saves what one replica of a model can take, leaves tokens read from the cache out of the input TPM, and shows what the whole model takes with the replicas that run now.

**Architecture:** The worker that watches the deployments writes down how many replicas were ready and when. Every minute of the request log is divided by the replicas of that minute before the existing calculation runs. A validation is divided by the replicas it was measured with, and its cached input is taken off. Everything is computed when the tab asks. The gateway does not change.

**Tech Stack:** Python 3.11 (FastAPI, SQLAlchemy async, Alembic, PostgreSQL), Next.js 16 with next-intl and TanStack Query.

**Spec:** `docs/superpowers/specs/2026-12-25-model-capacity-values-design.md`. Builds on `docs/superpowers/plans/2026-12-26-model-capacity-values.md`, whose code is on this branch.

## Global Constraints

- Nothing blocks a request. The gateway and its rule tables are not touched.
- Super admins only. All API error messages in English.
- Opening the screen never reads `LiteLLM_SpendLogs` and never reads the cluster.
- Migration 079 was never released: edit it in place, add no 080.
- The numbers on the recipe, deployment, validation and demand screens stay as they are.
- Words on screen: "레플리카", never "복제본" on this tab and on the deployment card. "무제한" where a word is needed. Never "속도 한도". Columns: RPM, 입력 TPM, 출력 TPM. `ko` and `en` keep equal keys.
- Input TPM = input tokens that were not read from the cache. Mean input length = with them.
- No new library. Code runs on Python 3.11.
- Tests with a database use a throwaway PostgreSQL (`RATE_LIMIT_TEST_DATABASE_URL`), never the user's.
- `claude/deployment-measured-throughput-394e7e` is merged locally and never pushed.

## Review Focus

1. The deployment is scaled to 0 or stopped. The tab opens, the measured value stays, and it says that no replica runs. Pinned in Tasks 5 and 6.
2. LiteLLM does not answer while a value per replica is saved. The form shows the saved value on its basis and not an empty form with "the basis has changed". Pinned in Task 6.
3. The deployment is deleted and made again under the same name. The saved value stays and the tab says it was found on another deployment. Pinned in Task 6.
4. The worker stood still for ten minutes, or two workers run at once. Minutes nobody watched are left out, and no minute counts twice. Pinned in Task 3.
5. A model server reports more cached tokens than there was input. The input TPM never becomes negative. Pinned in Task 2.

---

### Task 1: Bring in the measured throughput of deployments

**Files:**
- Merge: `refs/heads/claude/deployment-measured-throughput-394e7e`
- Modify: `backend/app/services/litellm_registration.py`, `backend/app/api/model_demand.py`, `backend/app/api/model_capacity.py`
- Test: `backend/tests/test_model_demand.py`, `backend/tests/test_model_capacity_api.py`

**Interfaces:**
- Produces: `names_routed_to(dep, connections: list[dict]) -> list[str]` in `litellm_registration.py`: the model names, sorted, whose every connection leads to this deployment. `capacity_evidence` uses it.

- [ ] **Step 1:** `git merge --no-ff` the branch. Expected: no conflict, one alembic head (`079_model_capacity`).
- [ ] **Step 2:** Run `tests/test_model_capacity_api.py`. Expected: `test_the_measured_value_is_a_fifth_lower_and_may_be_on_a_later_page` fails, as the shape of `scaling` changed.
- [ ] **Step 3:** Drop `scaling` from what `_measured` returns and from the test. Task 6 replaces both. In `test_model_demand.py` add `test_a_name_belongs_to_a_deployment_only_with_all_its_connections`: of the connections `[(a, here), (b, here), (b, elsewhere), (c, elsewhere), (None, here)]`, `names_routed_to` gives `["a"]`; a trailing `/` of the address does not matter; no connections give `[]`. Watch it fail, then move the loop out of `capacity_evidence`.
- [ ] **Step 4:** Run the whole backend suite and the frontend tests. Expected: only the known failures that need more than this database.
- [ ] **Step 5:** Commit `refactor(limits): share how a name is matched to a deployment`.

### Task 2: Tokens read from the cache

**Files:**
- Modify: `backend/app/db/models/custom_model_capacity.py`, `backend/migrations/versions/079_model_capacity.py`, `backend/app/jobs/collect_model_minutes.py`, `backend/app/services/model_minutes.py`, `backend/app/services/model_load.py`, `backend/app/api/model_capacity.py`
- Test: `backend/tests/test_collect_model_minutes.py`, `backend/tests/test_model_load.py`, `backend/tests/test_model_capacity_api.py`

**Interfaces:**
- `custom_model_minute` gains `cached_tokens`, `failed_input_tokens` (BigInteger) and `failed` (Integer), all not null. `input_tokens` stays the input of all calls, with cached tokens.
- Produces in `model_load.py`:

```python
class Counted(NamedTuple):
    """A minute as the log has it, all names on the servers together."""
    at: datetime; requests: int; input_tokens: int; output_tokens: int
    known: int; late: int; unanswered: int
    cached_tokens: int = 0; failed: int = 0; failed_input_tokens: int = 0

class Shape(NamedTuple):
    requests: int; input_tokens: int; output_tokens: int  # answered calls, and their means
    cached: float  # of their input, from 0 to 1

def shape_of(counted: Sequence[Counted]) -> Shape | None       # None without an answered call
def minutes_of(counted: Sequence[Counted]) -> list[Minute]     # Minute.input_tokens = without cached ones
```

- `read_minutes(...)` returns `list[Counted]`.

- [ ] **Step 1: Failing tests of the collecting job.** `add(..., cached=None)` writes `metadata.usage_object.prompt_tokens_details.cached_tokens`. `test_tokens_read_from_the_cache`: calls of (100 in, 90 cached), (100, none reported), (100, 250 cached) and a 503 with 30 input tokens give `input_tokens 330, cached_tokens 190, failed 1, failed_input_tokens 30`: more than the input counts as all of it. A `cached_tokens` that is no number (`"x"`, `null`, `-5`) counts as 0 and the hour is collected.
- [ ] **Step 2: Failing tests of the calculation.**
  - `test_input_without_what_was_cached`: 10 calls with 1000 in, 900 cached give 100.
  - `test_the_input_of_failed_calls_is_cached_like_that_of_the_others`: 80 answered (80,000 in, 72,000 cached) and 20 failed (20,000 in) in one minute give 10,000 and not 28,000.
  - `test_a_minute_of_failures_only_takes_the_share_of_all_minutes`: a second minute with 10 failed calls (10,000 in) next to the first gives 1,000; alone it gives 10,000.
  - `test_the_shape_of_the_calls`: means over the answered calls with cached input; `None` for failures only.
- [ ] **Step 3:** Run them. Expected: FAIL (missing columns and names).
- [ ] **Step 4:** Implement. Read the count in SQL with `CASE WHEN jsonb_typeof(...) = 'number'`, held between 0 and `prompt_tokens`. `model_capacity._minutes` returns `minutes_of(await read_minutes(...))`.
- [ ] **Step 5:** Run the three test files. Expected: PASS. Commit `feat(limits): leave tokens read from the cache out of the input a model took`.

### Task 3: How many replicas were ready, and when

**Files:**
- Create: `backend/app/services/replica_history.py`, `backend/tests/test_replica_history.py`
- Modify: `backend/app/db/models/custom_model_capacity.py`, `backend/app/db/models/__init__.py`, `backend/migrations/versions/079_model_capacity.py`, `backend/app/jobs/reconcile_deployments.py`, `backend/tests/conftest.py`

**Interfaces:**
- Table `custom_deployment_replicas`: `deployment_id` (FK to `custom_model_deployment`, `ON DELETE CASCADE`), `started_at`, `seen_at`, `ready` (JSONB, `{"aggregated": 5}` or `{"prefill": 6, "decode": 4}`). Primary key: deployment and `started_at`.
- Produces:

```python
class Span(NamedTuple):
    start: datetime; end: datetime; ready: dict[str, int]

def ready_counts(dep) -> dict[str, int]                 # from the row; all 0 while it is Missing
async def note_replicas(db, dep, now: datetime) -> None
async def read_spans(db, deployment_id, start, end) -> list[Span]
async def known_since(db, deployment_id) -> datetime | None
def sets(ready: dict, basis: dict) -> float             # 0 when the pools are not the same ones
def units_of(spans, basis, minutes: Sequence[datetime]) -> dict[datetime, float]
```

- [ ] **Step 1: Failing tests** in `test_replica_history.py`, on PostgreSQL:
  - the same count 60 s later moves `seen_at` and adds no row; another count starts a row; the same count after 5 min 1 s starts a row, after 5 min it does not;
  - a deployment that is `Missing` notes 0 though `ready_replicas` still says 3; P/D notes both pools from `pd_status`;
  - rows whose `seen_at` is older than 30 days go when a row starts; deleting the deployment deletes its rows;
  - `sets`: `{"aggregated": 5}` by `{"aggregated": 1}` is 5; `{6, 6}` by `{3, 2}` is 2; `{4, 2}` by `{3, 2}` is 1; `{4, 3}` by `{3, 2}` is 4/3; other pools or a 0 give 0;
  - `units_of`: with 3 replicas from 10:00:30 to 10:04:10 and 5 from 10:05:10 to 10:08:00, the minutes 10:01, 10:02, 10:03 have 3, and 10:06, 10:07 have 5; a span of 0 gives none; two spans that both cover a minute give it once;
  - `reconcile_once` notes a deployment it could read, and none when the cluster answered 500 for it.
- [ ] **Step 2:** Run. Expected: FAIL (no module).
- [ ] **Step 3:** Implement. `note_replicas` is one `UPDATE` of the newest row where the count is the same and `seen_at >= now - 5 min`, and an `INSERT` when it changed nothing. `reconcile_once` calls it inside the savepoint after the pass of a deployment, so the pass functions stay as they are.
- [ ] **Step 4:** Run the new file and all `tests/test_reconcile_*.py`. Expected: PASS. Commit `feat(limits): write down how many replicas of a deployment were ready`.

### Task 4: The calculation per replica

**Files:**
- Modify: `backend/app/services/model_load.py`
- Test: `backend/tests/test_model_load.py`

**Interfaces:**
- `Minute` gains `units: float = 1`; `load` is divided by it. `minutes_of(counted, units: Mapping[datetime, float] | None = None, input_known: bool = True)`: with `units`, minutes without one are left out; with `input_known=False` the input is 0. The cached share for minutes of failures only comes from all of `counted`.
- `recorded`, `what_if`, `by_hour` keep their signatures. The rates, gap and hours they return are whole numbers: decimals cut off, and at least 1 when there was some.

- [ ] **Step 1: Failing tests.**
  - `test_a_minute_counts_for_each_replica`: `GOOD` and its slow minutes with 5 times the calls and `units=5` give the same proposal as today; whether a minute is slow or can be judged is told by the real number of calls.
  - `test_values_are_cut_to_whole_numbers`: 10 calls by 3 units give 3; 1 call by 3 units gives 1.
  - `test_what_if_compares_what_a_replica_got`: 900 calls by 3 units with 200 RPM refuse 300 of 900.
  - `test_an_unknown_input_decides_nothing`: with `input_known=False`, `GOOD + slow_at(5, 10)` is still `other_cause`, `rates[1]` is 0 and no gap names it. The same for a model that puts out no tokens.
  - `test_a_server_that_grows_and_shrinks`: a simulated day over which the replicas go from 3 to 5, and one from 5 to 3; the proposal per replica lies between 90% and 110% of what one takes. Without `units`, the second proposes more than 3 replicas take.
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement: a rate of 0 is left out where a slow minute is called busy. **Step 4:** Run the file. Expected: PASS, in under 10 s. Commit `feat(limits): work out what one replica can take`.

### Task 5: What a validation says of one replica

**Files:**
- Create: `backend/app/services/measured_value.py`, `backend/tests/test_measured_value.py`
- Modify: `backend/app/services/deployment_capacity.py`

**Interfaces:**
- `deployment_evidence(measurement, dep, discount_percent=..., *, per_replica=False)`: with it, neither the replicas that are ready nor the number of them matters, and `scaling` is None. A router that is not applied still refuses.
- `measured_counts(run) -> dict[str, int | None]` in `deployment_capacity.py`.
- Produces:

```python
RESERVE = 0.2
def basis_of(dep, saved: dict | None, measured: dict | None) -> dict[str, int]
async def fitting_run(db, dep) -> Run | None            # the newest
def cached_share(run) -> tuple[float, str]              # and "requests" | "server" | "load"
def value_of(run, basis, input_known: bool = True) -> dict
# {"run_id", "measured_at", "rates": {rpm, input_tpm | None, output_tpm},
#  "input_unknown": None | "pd" | "replayed" | "cached",
#  "shape": {"input_tokens", "output_tokens", "cached" | None} | None, "cached_from": "requests" | "server" | "load" | None}
```

- [ ] **Step 1: Failing tests**, with the helpers of `test_recipe_deployment_capacity.py`:
  - `basis_of`: ordinary serving is always `{"aggregated": 1}`; P/D takes the saved `{3, 2}`, then the measured `{6, 4}` as `{3, 2}`, then the configured counts with 0 as 1; a saved basis of the other serving mode is not taken.
  - `fitting_run`: finds the validation of the recipe for a deployment with 4 replicas of which 1 is ready, and for one that is stopped with 0; none after the image changed; the newest of two.
  - `value_of`: 480 RPM, 1,966,080 input and 245,760 output TPM measured on 2 replicas with `cache_ratio` 90 and nothing reported give 192, 78,643 and 98,304 for one, `cached_from` "load"; for P/D measured with `{6, 4}` and the basis `{3, 2}`, half.
  - `cached_share`: 0.88 of the requests before 0.7 of the server before the load; 0.96 with a load of 90% is not believed and the next is asked; exactly 0.95 is.
  - a replayed conversation has no input TPM and says "replayed"; a load with `cache_ratio` 100 says "cached"; `input_known=False` says "pd".
  - the shape comes from `result.metrics` (`total_input_tokens / completed`), otherwise from the lengths of the load.
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run with `test_recipe_deployment_capacity.py`, `test_deployment_capacity.py`, `test_model_demand.py`. Expected: PASS. Commit `feat(limits): work out what a validation says of one replica`.

### Task 6: The API

**Files:**
- Modify: `backend/app/api/model_capacity.py`, `backend/app/db/models/custom_model_capacity.py`, `backend/migrations/versions/079_model_capacity.py`
- Test: `backend/tests/test_model_capacity_api.py`

**Interfaces:**
- `custom_model_capacity` gains `basis` (JSONB, null = the whole model) and `deployment_id` (UUID without a foreign key, as it says where the value was found even when that is gone).
- `GET ""` answers with `names, partly_shared, names_known, basis, deployment {id, name, ready} | None, running (sets now) | None, stored {rpm, input_tpm, output_tpm, first_token, basis, deployment_id, updated_by, updated_at, everywhere} | None, measured (value_of + input_times | None) | None, until, days, first_token, input_known, since | None, left_out, recorded {state, met, rates, gap, shape}, hours`.
  - `input_times`: mean input of all calls of the period by that of the validation, when there are at least 100 answered calls and it is over 1.25 or under 0.5.
  - `since`: when the counts began, if a minute before it was left out.
  - `input_known` is False for P/D when 99% or more of the input of the period is reported as cached. Then the input rates are None.
- `GET "/what-if"` takes `deployment` and `basis` (JSON) together, or neither: 422 otherwise.
- `PUT ""` takes `deployment` and `basis` in the body. 409 `"The deployment behind this model has changed since you opened the page. Reload it and check the values"` when they are not the ones now.
- The deployment of a name: the only live deployment for which `names_routed_to` has it. While LiteLLM does not answer: the one saved with the value, on the saved basis.

- [ ] **Step 1: Failing tests** (the `db` fixture creates the tables of the deployments too):
  - one deployment: `basis {"aggregated": 1}`, `running` 5 with 5 ready, records of 1,000 calls a minute under 5 replicas propose per replica;
  - two deployments under one name, an external address, and a deployment of a validation: `basis` None, records of the whole;
  - P/D: basis from the saved value, `running` as the smaller pool allows;
  - minutes without a count are left out: `left_out`, `since`, state `none` when there is no other;
  - stopped deployment: `running` 0, `measured` still there;
  - LiteLLM down with a saved value per replica: its basis and deployment, the records per replica, 502 on saving;
  - saving writes basis and deployment to all names; 409 when the basis or the deployment differs; a deployment made again leaves the value and another `deployment_id`; names saved on different bases are not `everywhere`;
  - what-if per replica; 422 for a basis without a deployment, with wrong pools or a 0;
  - `input_times` at 1.25 (none), 1.26, 0.5 (none), 0.49, and with 99 calls (none);
  - P/D with 99% cached: input rates None in both rows, RPM and output there; with 98% they are there.
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run the file, then the whole suite. Expected: PASS but for the known failures. Migrate an empty database up to head and down to 078 and up again. Commit `feat(limits): show and save what one replica can take`.

### Task 7: Validations keep how much was cached

**Files:**
- Modify: `backend/app/services/portal_bench_runner.py`
- Test: `backend/tests/test_benchmark_agentic.py`, `backend/tests/test_capacity_search.py`

**Interfaces:** `Sample` gains `cached: int | None = None` as its last field. `summarize` gives `total_cached_tokens` when any sample has it, others counting 0. `confirmed_metrics` adds it up over the rounds that have it.

- [ ] **Step 1: Failing tests:** a stream with `prompt_tokens_details: {"cached_tokens": 90}` gives 90, with `null` or without details `None`; `summarize` of 90, None, 0 gives 90 and of None, None no key; three confirmed rounds with 90, no key, 60 give 150. The full run in `test_benchmark_agentic.py` reports the tokens its server says were cached.
- [ ] **Step 2:** Run. Expected: FAIL. **Step 3:** Implement. **Step 4:** Run all `tests/test_*bench*.py tests/test_capacity_search.py`. Expected: PASS. Commit `feat(benchmarks): keep how much of the input the server read from its cache`.

### Task 8: The screens and the guide

**Files:**
- Modify: `frontend/src/lib/model-capacity.ts`, `frontend/src/hooks/use-model-capacity.ts`, `frontend/src/components/model-capacity.tsx`, `frontend/src/components/deployment-capacity.tsx`, `frontend/messages/ko.json`, `frontend/messages/en.json`, `docs/gateway-model-limits.md`
- Test: `frontend/tests/model-capacity.test.mjs`

**Interfaces:**

```ts
export type Basis = { aggregated: number } | { prefill: number; decode: number } | null;
export const sameBasis: (a: Basis, b: Basis) => boolean;
export function basisMessage(basis: Basis): [key: "wholeModel" | "perReplica" | "perSet", values: Record<string, number>];
export function startOf(found: ModelCapacity): StoredCapacity | null;   // null when it was saved on another basis
export function isSaved(limits, firstToken, stored, basis, deployment: string | null): boolean;
export function totalOf(limits: Rates | null, running: number): Rates;  // decimals cut off, an empty one stays empty
export function whatIfPath(found: Pick<ModelCapacity, "names" | "basis" | "deployment">, days, firstToken, limits): string | null;
```

- [ ] **Step 1: Failing tests** of these functions: P/D bases compare by their counts; a value of another basis starts an empty form and is not "saved"; the same value of another deployment can be saved; 200 by 4/3 sets gives 266; the question carries `deployment` and `basis={"aggregated":1}` only when there is one; a measured input of `null` fills an empty cell.
- [ ] **Step 2:** Run `node --test tests/model-capacity.test.mjs`. Expected: FAIL. **Step 3:** Implement the functions, then the tab with the texts of the spec: the basis as the title of the table and the chart, the shape under both rows, **지금 모델 전체**, the sentence about cached tokens, the left-out minutes, the seven states with the three reasons for none, the notices about another basis, another deployment and a changed length of the input. On the deployment card the line about cached tokens and 레플리카.
- [ ] **Step 4:** In `docs/gateway-model-limits.md` rewrite "모델이 받을 수 있는 값을 찾기" for one replica: what it is, when it is the whole model, what the row **지금 모델 전체** shows, cached tokens, P/D and vLLM 0.31, and the new messages.
- [ ] **Step 5:** Run `npx tsc --noEmit`, `npx eslint` on the changed files, `node --test tests/*.test.mjs`. Expected: PASS. Commit `feat(limits): show the values of a model per replica`.
- [ ] **Step 6:** Build the screens on throwaway data and look at every basis, state and notice in the browser, on a wide and on a phone screen, in light and dark.
