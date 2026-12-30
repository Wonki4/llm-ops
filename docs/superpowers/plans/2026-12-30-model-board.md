# Model Board, Stage 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One screen that follows every called name to the model that answers, its deployments and the GPUs they hold, folded where nothing is entangled or wrong.

**Architecture:** The worker reads each cluster and LiteLLM once a minute and stores a compact copy, one row per source. A pure function joins the copies with the portal's tables, groups, folds and finds what to look at. One endpoint returns the result, and the screen only draws it.

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy async, alembic, kubernetes_asyncio (raw JSON), Next.js, next-intl, TanStack Query, node:test. No new library.

**Spec:** `docs/superpowers/specs/2026-12-30-model-board-design.md` (stage 2, live usage, is not part of this plan)

## Global Constraints

- The screen never asks a cluster or LiteLLM. One source is read at most once a minute, whatever the number of workers or viewers.
- Pods as raw JSON, 200 per page, at most two pages in memory per cluster, parsed one at a time over all clusters. 20 s per cluster. A slow cluster never delays another one.
- Unfolded groups and folded rows add up to the used GPUs of the bars.
- Never stored, logged or sent: API keys, passwords, the query of an address, the whole answer of `/router/settings`.
- What is wrong is never folded. A source not read for more than 3 minutes is named and drawn faint, and nothing from it is a problem.
- Only super admins. API errors in English. Screen words in ko and en: **모델 현황판**, **현황판**, **연결 경로**, **살펴볼 것**. Never "토큰까지", "이하", "초과".
- Python 3.11 at most. The team users' graph stays as it is.

## Review Focus

- Clusters: registered twice, no right to list nodes or all pods, gone while it is read, nodes with several GPU resources or no label.
- Names: an alias that LiteLLM also lists as a model, a wildcard name as target, rules that point at each other, one deployment behind fifty names.
- A model with entries in a cluster, at a provider and at an unknown address all at once.
- A rollout: two ReplicaSets with different labels, pods that end, more ready pods than wanted.
- First minutes: no source read yet, only LiteLLM read, only clusters read, a new screen with an old backend.

---

### Task 1: Storage and the reader of one cluster

**Files:** Create `backend/migrations/versions/085_board_source.py`, `backend/app/db/models/custom_board_source.py`, `backend/app/services/board_cluster.py`. Modify `backend/app/db/models/__init__.py`. Test `backend/tests/test_board_cluster.py`.

**Interfaces, produces:**
- `CustomBoardSource(source: str pk, tried_at, seen_at | None, error: str | None, data: dict | None)`. `source` is `litellm`, `default` (the portal's kubeconfig) or the id of a registered cluster.
- `read_cluster(k8s: K8sClient, namespaces: set[str], naming: GpuNaming, now: datetime) -> dict`
- `GpuNaming(label_key: str, names: tuple[tuple[str, str, str], ...], resources: tuple[str, ...])` with `(label key, label value, profile name)`.
- The dict:
  - `uids` of the nodes, `partial: bool`
  - `pools: [{type, resource, total, free, most_free, unusable}]`, the last three None where not all pods can be seen
  - `namespaces: {name: {paths, services, unavailable: [kind]}}`, the form of `read_routes`
  - `workloads: [{ns, kind, name, owner, app, engine, labels: [dict], desired, pods, ready, per_pod, gpus: {"type|resource": n}, waiting: {"type|resource": pods}, troubles: {kind: {count, pods: [{name, message}]}}}]`, kinds `waiting`, `crash`, `image`, `slow`

- [ ] Tests with a played API server over HTTP (paging, 403 and 410 are real answers): GPUs per type and resource; cordoned and not ready nodes; ended, waiting and terminating pods; init containers; unscheduled pods by node selector; each trouble and the later of the two times for `slow`; ReplicaSet to Deployment by its hash; label sets of a rollout; a Deployment without pods; Jobs have no engine; namespaces with vLLM or SGLang pods are read too; no right for nodes, for all pods, for one kind; what is not needed is dropped.
- [ ] See them fail, implement, green, commit.

### Task 2: The loop and LiteLLM

**Files:** Create `backend/app/jobs/read_board_sources.py`. Modify `backend/app/worker.py`, `backend/app/clients/litellm.py` (`get_router_settings()`), `backend/tests/conftest.py`. Test `backend/tests/test_read_board_sources.py`.

**Interfaces, produces:**
- `read_litellm(client) -> dict`: `models: [{name, id, base, provider}]`, `aliases: {name: model}`, `fallbacks: [{kind, from, to: [names]}]`, kinds `error`, `context`, `policy`.
- `read_once()`, `board_loop(interval_seconds=60)`.

- [ ] Tests: two workers at once read a source once; a failing or slow source keeps its old data, notes the error and does not hold up others; rows of removed clusters go; namespaces come from the portal's rows and LiteLLM's `.svc` addresses; key, password and query are in no stored row and no log line; aliases as string and dict; plain list, dict and `*` fallbacks; `/router/settings` missing.
- [ ] See them fail, implement, green, commit.

### Task 3: The board

**Files:** Create `backend/app/services/model_board.py` (join, group, fold, problems), `backend/app/services/board_clusters.py` (same cluster read twice, pools). Test `backend/tests/test_model_board.py`.

**Interfaces, produces:**
- `merge(sources: list[ClusterSource]) -> tuple[list[Cluster], dict[str | None, str]]`: clusters that share a node UID become one; the map gives the id of the one that stands for each.
- `build_board(litellm, clusters, rules, deployments, externals, stacks, now) -> dict`:
  - `read_at`, `late: [{source, name, seen_at, error}]`, `reading_first: bool`
  - `pools: [{id, cluster_id, cluster, type, resource, total, used, free, most_free, unusable, partial, late}]`
  - `problems: [{kind, name, more, count, target, via, group, item}]`
  - `groups` and `folded: {single: [group], cloud: [{provider, models}], unknown: [names], unlinked: [unit], others: [{cluster_id, ns, name, gpus}]}`
  - group: `{id, called, models, units, folded: [ids]}`; unit: one deployment, or Prefill and Decode as `roles`.

- [ ] Tests, one per line of the spec's list of checks, and the Review Focus.
- [ ] See them fail, implement, green, commit.

### Task 4: The endpoint

**Files:** Create `backend/app/api/model_board.py`. Modify `backend/app/main.py`. Test `backend/tests/test_model_board_api.py`.

**Interfaces, produces:** `GET /api/admin/serving/board` as `build_board` returns it; 403 for others.

- [ ] Tests on a real PostgreSQL: a changed rule shows at once; nothing is asked of clusters or LiteLLM; 403; nothing secret in the answer.
- [ ] See them fail, implement, whole backend suite, commit.

### Task 5: The screen

**Files:** Create `frontend/src/lib/model-board.ts` (types, search, path, map layout), `frontend/src/hooks/use-model-board.ts`, `frontend/src/components/model-board/` (`board.tsx`, `group.tsx`, `lines.tsx`, `gpu-map.tsx`, `details.tsx`, `folded.tsx`). Modify `frontend/src/app/(app)/admin/models/topology/page.tsx`, `frontend/src/components/routing-graph.tsx` (title and back link move to the page), `frontend/messages/ko.json`, `en.json`. Test `frontend/tests/model-board.test.mjs`.

- [ ] Tests of the library: search keeps whole groups; the emphasized path of a model, a deployment and a GPU type; the map fills its area, small ones fold; the address keeps and restores what is open.
- [ ] See them fail, implement, `tsc`, `eslint`, node tests, build, commit.
- [ ] Look at it: 1280 px, 375 px, dark, English, long names, no source read, one cluster late, old backend.

### Task 6: Scale

- [ ] 300 models, 5 clusters, 3,000 pods each, played over HTTP: answer within 1 s, worker grows by at most 60 MB, no turn of the event loop longer than 0.1 s. Correct what does not hold.

### Task 7: Whole suites, one independent review of the branch, one fix pass, then show the screen.
