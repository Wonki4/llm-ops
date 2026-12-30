# Model Board, Stage 2 (Usage) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The model board shows how much the assigned GPUs really do: the last 5 minutes, and the highest value of the last 7 days, so that idle GPUs can be found.

**Architecture:** Right after the worker has read the pods of a cluster, it asks the Prometheus of that cluster about six questions and adds the answers up per workload of Kubernetes. Each day of a cluster has one row with that day's highs. The current values and the merged highs are stored beside the cluster's row of stage 1, and the board only reads them.

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy async, alembic, httpx, PromQL, Next.js, next-intl, node:test. No new library.

**Spec:** `docs/superpowers/specs/2026-12-31-model-board-usage-design.md`

## Global Constraints

- The screen never asks Prometheus. One cluster is asked at most once a minute, whatever the number of workers or viewers.
- A usage reading takes at most 10 s, and one answer at most 8 MiB. No pod name is written into a question.
- Whatever fails with Prometheus leaves the rest of the board as it is.
- "거의 쓰지 않음" only when certain. What is not known is never 0.
- Values older than 3 minutes are not shown.
- Never stored, logged or sent: the address and the token of Prometheus, the text of its errors.
- Only super admins. API errors in English. Screen words in ko and en. Never "토큰까지", "이하", "초과", "속도 한도", and never "여유" for GPU utilisation.
- Python 3.11 at most. The gateway and LiteLLM stay as they are.

## Review Focus

- A gap in the scrapes, or a new Prometheus: a counter that appears with a million requests must not become a high RPM, but it does mean "there were requests".
- The change of day, a worker that was off for hours, a turn that comes late or early: time is counted, not turns.
- One cluster registered twice, with other names for its GPU types and Prometheus on one side only.
- A server on many nodes: only its leader has the numbers of the engine.
- A new screen with an old backend, and the first minute after the new worker starts.

---

### Task 1: The current values of one cluster

**Files:** Create `backend/app/services/board_usage.py`. Modify `backend/app/services/board_cluster.py`. Test `backend/tests/test_board_usage.py`, `backend/tests/test_board_cluster.py`.

**Interfaces, produces:**
- `read_cluster(...) -> tuple[dict, dict[tuple[str, str], Pod]]`: the data of stage 1, and the pods by namespace and name. `Pod(owner: tuple[str, str, str], gpus: dict[str, int], serves: bool)`; `owner` is namespace, kind, name; `serves` is False for the workers of a server on many nodes. Only pods that hold GPUs or whose workload has an engine.
- `read_usage(http: httpx.AsyncClient, conn: PrometheusConnection, pods, engines: dict[tuple, str | None]) -> dict[str, dict]` by `"ns/kind/name"`, each: `util: {pool: [mean, GPUs known]}`, `busiest: {pool: value}`, `util_read: bool`, `engine_read: bool`, `kv | running | waiting | rpm: float | None`, `asked: bool`, `stuck: int`.
- `UsageError(code)` for an answer that cannot be used.

**Rules:**
- Utilisation of a pod: the higher of `DCGM_FI_DEV_GPU_UTIL(_RATIO)` and `DCGM_FI_PROF_GR_ENGINE_(UTIL_RATIO|ACTIVE)`, at most 1; pod from `exported_pod` before `pod`; only pods that hold GPUs.
- Engine values: per (namespace, pod, `engine`, `engine_index`, `dp_rank`) the largest, then the sum; `kv` the largest. The gauges of SGLang with `priority=""`; its finished requests per `is_streaming` and `priority`, which are apart there.
- `asked`: finished, running or waiting requests above 0, or a counter that was not there 5 minutes ago and is above 0. The latter never counts as RPM.
- `stuck`: pods whose `min_over_time(...[5m])` is above 0 and that had the value 5 minutes ago. vLLM without `_by_reason` and `num_decode_prealloc_queue_reqs` of SGLang only with `kv` above 0.9.

- [ ] Tests with a played Prometheus (`httpx.MockTransport` that answers by the names in the question): each rule above, the cluster label in every selector, a pod of an unknown name, a false 0, NaN, a server on many nodes, two GPU types, an answer above 8 MiB, an error answer whose text is not repeated.
- [ ] See them fail, implement, green, commit.

### Task 2: Days, highs, and what is hardly used

**Files:** Create `backend/app/services/board_days.py`. Test `backend/tests/test_board_days.py`.

**Interfaces, produces:** pure functions.
- `start_of(day: date, zone: ZoneInfo) -> datetime`
- `merge_past(days: dict[date, dict], today: date, zone) -> dict`: of the 7 days before today, `{days: n, workloads: {key: {high, util, asked, util_days, engine_days, held: {pool: n}}}}`.
- `add_reading(day: dict | None, past: dict, now: dict, held: dict[str, dict[str, int]], at: datetime, zone) -> dict`: the row of today, `{at, past, workloads: {key: {high, util: {pool: [mean, busiest]}, asked, util_read, engine_read, gpus: {pool: {"8": seconds}}}}}`.
- `usage_of(day: dict, now: dict, held, engines, at, zone) -> dict`: what the board gets, `{days, workloads: {key: {now, high, idle: {pool: n} | None}}}`.

**Rules:** a reading stands for the time since the one before, at most 120 s. A day is read when that is at least 90% of the day (today: of the time so far). Idle as in the spec: 7 past days and today; `busiest` below 0.05 and RPM below 10, or for an engine no request at all. The number is the smallest, over the days, of what was held during at least 90% of the day, and never more than now. Jobs and bare pods that are gone are dropped.

- [ ] Tests: each line of "거의 쓰지 않은 GPU에 들어가면 안 되는 것" in the spec, a rollout that leaves gaps of minutes, one deployment that is really idle, the change of day, a day of 23 hours, turns every 50 s and every 110 s.
- [ ] See them fail, implement, green, commit.

### Task 3: Storage, the loop, and deployment

**Files:** Create `backend/migrations/versions/086_board_usage.py`, `backend/app/db/models/custom_board_usage_day.py`. Modify `backend/app/db/models/custom_board_source.py`, `backend/app/db/models/__init__.py`, `backend/app/jobs/read_board_sources.py`, `backend/tests/conftest.py`, `deploy/helm/litellm-platform/templates/worker-deployment.yaml`, `docker-compose.yml`, the Kustomize notes. Test `backend/tests/test_read_board_sources.py`.

**Interfaces, produces:** `custom_board_source.usage | usage_seen_at | usage_error`; `custom_board_usage_day(source, day, data)`, primary key source and day. `usage_error` is `not_connected`, `settings`, `timeout`, `HTTP 503` or the name of an error.

- [ ] Tests on PostgreSQL: the cluster's data is stored before Prometheus is asked, and stays when that fails or is slow; two workers ask once; not connected clears what was there; a second cluster with the same address and no label gives `settings`; past days are merged once; old days and the days of removed clusters go; address and token are in no row and no log line.
- [ ] See them fail, implement, green. `helm template` shows the variables at the worker. Commit.

### Task 4: The board's answer

**Files:** Modify `backend/app/services/board_clusters.py`, `backend/app/services/model_board.py`, `backend/app/api/model_board.py`. Test `backend/tests/test_model_board.py`, `backend/tests/test_model_board_api.py`.

**Interfaces, produces:**
- `Board.usage: [{cluster_id, name, state: "read" | "late" | "none" | "settings", seen_at, error, days}]`. Clusters that nobody asked yet, and those that are late themselves, are not in it.
- `Unit.usage: null | {now: {kv, running, waiting, rpm}, parts: [{role, now, high, pools: {pool id: {now, known, high}}}], pools: {pool id: {now, known, high}}}`. Of a pair `running` and `rpm` are those of Decode, `waiting` the sum, `kv` the higher one.
- `Board.idle: [{unit, group, name, ns, pool, gpus, util, rpm, note: "fallback" | "no_name" | "unlinked" | null}]`, the most GPUs first; `unit` is an id, and `group` is null where nothing can be opened.
- Problem kind `queue`, right after `no_router`.

- [ ] Tests: a pair, a pair with one idle side, a late usage (no values, no problem, no idle, the rest stays), one cluster registered twice, notes, a problem unfolds its group and an idle deployment does not.
- [ ] See them fail, implement, whole backend suite, commit.

### Task 5: The screen

**Files:** Create `frontend/src/components/model-board/usage.tsx`. Modify `frontend/src/lib/model-board.ts`, `board.tsx`, `flow.tsx`, `details.tsx`, `gpu-map.tsx`, `words.tsx`, `frontend/messages/ko.json`, `en.json`. Test `frontend/tests/model-board.test.mjs`.

**Interfaces, produces:** `busy(units: Unit[], pool: string): { util: number | null; known: number; held: number }`, used by the bars, the GPU cells and the map, so that they always agree.

- [ ] Tests of the library: `busy` weighs by GPUs and leaves out what is not known; the bar equals the map; a search and a cluster narrow the idle list; a board without the new fields.
- [ ] See them fail, implement; types, eslint, build, tests; commit.

### Task 6: Against a real Prometheus and in the browser

- [ ] A throwaway Prometheus that scrapes played exporters (both DCGM names, `exported_pod`, double scrape, `dp_rank`, priorities, both request modes, Prefill and Decode, a server on many nodes, two clusters on one Prometheus): every question is accepted and every value is right.
- [ ] 5 clusters with 3,000 pods and 1,000 GPUs each: memory of the worker at most 10 MB above stage 1, the board answers within a second.
- [ ] The screen at 1280 and 375 px, dark, English, long names, an old backend.
- [ ] Whole suites, a fresh reviewer over the branch, fix what is important.
