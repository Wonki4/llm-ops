# Deployment Measured Throughput Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The RPM and TPM a recipe validation measured show on every deployment that still runs that configuration, scaled by its replica counts, and feed the per-model limit proposal.

**Architecture:** One judgement in `deployment_capacity.py` serves the deployment screens and the limit proposal. A measurement counts for a deployment when the stored identity matches at the measured counts, or when the deployment equals the settings the passed validation saved. The counts are then carried over by `capacity_scaling.py`.

**Tech Stack:** FastAPI, SQLAlchemy, Next.js, next-intl

**Spec:** `docs/superpowers/specs/2026-12-22-deployment-measured-throughput-design.md`

## Global Constraints

- No migration, no stored rates, no cluster read or Job when a screen opens.
- `recipe_validation_marks.py` and the recipe detail screen belong to another session and stay unchanged.
- Snapshots can hold credentials: they are compared, never returned.
- ko and en messages are added together. Korean copy uses plain sentences.
- Tests run with `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python`; Postgres-only test files are left out.

## Review Focus

- A published deployment edited after its measurement must not lend its new settings to other deployments of the recipe (Task 2).
- An air-gapped validation adds three environment variables to the row and to each P/D pool; the deployment has none of them (Task 2).
- One run counts for several deployments: the proposal must use the one the admin chose (Task 3).
- A P/D pool scaled from the portal is stored before its pods are up: no scaled value until they are (Task 2).
- A validation planned before llm-d releases has a snapshot today's code cannot run: no value, no error (Task 2).

### Task 1: Scaling rules

**Files:** Create `backend/app/services/capacity_scaling.py`, `backend/tests/test_capacity_scaling.py`

- [x] Done in b91c8d7: `replica_counts`, `replica_scaling`, `scaled_rates`, `routes_by_prefix`.

### Task 2: Which measurement counts

**Files:** Modify `capacity_identity.py`, `deployment_capacity.py`; tests `test_deployment_capacity.py`, `test_recipe_deployment_capacity.py`

**Interfaces (produces):**
- `capacity_identity.deployment_identity(dep, measured: dict | None = None) -> str`: with a serving snapshot, the identity at that snapshot's replica counts.
- `capacity_identity.validated_configurations(candidate, assets) -> list[dict]`: the deployment fields as the recipe gave them, and as the validation pinned them.
- `capacity_identity.runs_configuration(dep, measured: dict) -> bool`
- `deployment_capacity.Measurement(run, candidate=None, assets=None, recipe_ids=frozenset())`; `candidate` only for a passed attempt.
- `deployment_capacity.load_measurements(db, *, deployments=None, run_id=None, offset=0, limit=None) -> list[Measurement]`, newest first.
- `deployment_capacity.deployment_evidence(measurement, dep, discount_percent) -> (entry | None, reason | None)`; the entry has `rates`, `measured_rates`, `scaling`, `source`, `workload`, `llmd_release`. New reasons: `other_cluster`, `shared_router`.

- [x] Write failing tests on SQLite with a real validation job, candidate and recipe-made deployment
- [x] Implement, run, commit

### Task 3: Screens' queries and the limit proposal

**Files:** Modify `model_deployments.py` (`_capacity_summaries`), `model_demand.py`; tests as above and `test_model_demand.py`

- [x] `GET /api/model-deployments/capacity` and `/{id}/capacity` include recipe measurements and release names
- [x] `GET /api/model-demand/baselines` returns one item per run and deployment; `POST /simulate` takes `deployment_id`
- [x] Commit

### Task 4: Screens

**Files:** Modify `deployment-capacity.tsx`, `model-demand.tsx`, `types/index.ts`, `messages/{ko,en}.json`; create `frontend/src/lib/capacity-scaling.ts` and its node test

- [x] Card: badge with both counts, source and date, request shape, ratio and release notices, measured and scaled rows
- [x] Demand: option key is run and deployment, both counts in the option, measured and scaled rates under the choice
- [x] tsc, eslint, node tests, build, screenshots with mocked responses, commit
