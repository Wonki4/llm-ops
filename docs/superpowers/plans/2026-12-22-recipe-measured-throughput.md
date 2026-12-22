# Recipe Measured Throughput Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The recipe page shows the RPM, input TPM and output TPM a validation measured for exactly the saved settings, with the conditions they were measured under.

**Architecture:** The settings comparison behind the "validated" mark is split into two helpers that the mark and the new `recipe_measurements.py` share. A read-only endpoint returns the confirmed capacity searches of the matching validations. A new card at the top of the recipe page shows them; the existing KV and throughput cards move under an "Estimate" heading.

**Tech Stack:** FastAPI, SQLAlchemy async, pytest, Next.js 16, React Query, next-intl.

**Spec:** `docs/superpowers/specs/2026-12-22-recipe-measured-throughput-design.md`

## Global Constraints

- The "validated" mark's rule and output do not change. `validation_marks` still stops at the first match, so the recipe list decrypts no more candidates than today.
- The endpoint is super user only, reads the DB only, starts nothing and writes nothing. No migration.
- The response carries only the fields the spec lists: never env, engine args or storages.
- Do not require `capacity_search.scope == "deployment"`. Routed candidates record `endpoint`.
- Files owned by another session, not to be edited here: `deployment_capacity.py`, `capacity_scaling.py`, `capacity_identity.py`, `model_demand.py`, `model_deployments.py`, `deployment-capacity.tsx` and the model demand screens.
- ko and en messages are edited together as text edits, then checked with `json.load` and a key parity check.
- Backend tests use `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python`. Leave out `test_keys.py`, `test_teams.py`, `test_team_requests.py`, `test_me.py` and `tests/e2e`.
- Commits end with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`. No push.

## Review Focus

1. A validation that passed without a capacity search: no rates, and the card says that maximum throughput was not measured.
2. A validation from before llm-d releases (`llmd_release_id` null), or no default release: the entry still shows, without a release.
3. A final attempt still running or failed after a passed comparison: only passed attempts count.
4. Rates that are missing, negative, not finite or not numbers: the run is skipped, nothing crashes.
5. A search that ended at the offered-rate ceiling or was held back only by the load generator: `may_be_higher` is true.

---

### Task 1: Measured throughput service and endpoint

**Files:**
- Modify: `backend/app/services/recipe_validation_marks.py`
- Create: `backend/app/services/recipe_measurements.py`
- Modify: `backend/app/api/serving_recipes.py` (next to `recipe_default_target`)
- Test: `backend/tests/test_recipe_measurements.py`

**Interfaces (produces):**
- `recipe_validation_marks.Evidence`: frozen dataclass `candidate, job_id, job_name, release_id, by_search`.
- `async passed_candidates(db, recipes) -> dict[uuid.UUID, list[Evidence]]`, selected candidates first, then newest.
- `async measured_settings(db, evidence) -> dict | None`, the compared settings of what was measured.
- `current_settings(recipe) -> dict | None`.
- `recipe_measurements.measured_throughput(db, recipe) -> dict`, shaped as in the spec's 조회 section, with `cluster_id` instead of a cluster object because the page already resolves names.
- `GET /api/admin/serving-recipes/{recipe_id}/measured-throughput`.

- [ ] **Step 1: Write the failing tests** using `create_job`, `db`, `user`, `protocol` from `tests.test_recipe_validations`. A helper `measure(db, job, candidate, **overrides)` adds a passed attempt and its succeeded run with a confirmed search. Tests:
  - tag image and PVC path recipe, scope `endpoint`: one measurement with rates `{"rpm": 480, "input_tpm": 1966080, "output_tpm": 245760}` and the workload, slo, pools, cluster, release and validation fields
  - gone after an engine argument changes, back when it is restored, kept on rename
  - unconfirmed search, failed attempt, failed run, NaN or missing rate: none
  - same conditions twice: the newest only; different input length: both, newest first
  - GPU override: `gpu_differs` true only when the recipe names another GPU
  - P/D pools: roles and replicas of both pools
  - release differs from the default: `is_default` false and `default_release` named; legacy validation: `llmd_release` null
  - `may_be_higher`: true with no failure above the best rate, true when failures above it are only `runner_delay` or `arrival_rate`, false with `latency` or `errors`
  - passed without a search: `passed_without_search` names the validation
  - the response JSON does not contain `private-test-value`
  - unknown recipe: 404
- [ ] **Step 2: Run them, expect failure** on the missing module.
- [ ] **Step 3: Implement.** One row per condition key: workload with the scenario's `input_hash`, slo, pools and cluster.
- [ ] **Step 4: Run the new tests and `tests/test_recipe_validations.py tests/test_llmd_release_flows.py`**, expect pass.
- [ ] **Step 5: Commit** `feat(recipes): return the throughput validations measured for a recipe`.

### Task 2: Measured throughput card

**Files:**
- Create: `frontend/src/components/recipe-measured-throughput.tsx`
- Modify: `frontend/src/components/benchmark-workload-summary.tsx` (accept `Pick<BenchmarkRun, "kind" | "params" | "result">`)
- Modify: `frontend/src/hooks/use-api.ts`, `frontend/src/types/index.ts`, `frontend/messages/ko.json`, `frontend/messages/en.json`
- Modify: `frontend/src/app/(app)/admin/recipes/[id]/page.tsx`

**Interfaces:**
- Consumes the Task 1 endpoint.
- Produces `useRecipeMeasuredThroughput(recipe)` keyed on `recipe.id` and `recipe.updated_at`, and `<RecipeMeasuredThroughput recipe={recipe} />` with `data-testid="recipe-measured-throughput"`.

- [ ] **Step 1: Write a Playwright script** in the scratchpad with mocked `/api/proxy` answers for: measured, two conditions, other GPU and other release, passed without a search, none, request error. It asserts the card's texts and that the card is above the estimate heading.
- [ ] **Step 2: Run it, expect failure** because the card does not exist.
- [ ] **Step 3: Implement** the card outside `SavedCapacity`, so that it does not wait for the cluster lookup. Empty states link to `/admin/benchmarks/validations/new?recipes=<id>`.
- [ ] **Step 4: Run the script, `tsc --noEmit`, `eslint`, `next build`, `node --test tests/*.test.mjs` and the ko/en key parity check**, expect pass.
- [ ] **Step 5: Commit** `feat(recipes): show measured throughput above the estimates`.

### Task 3: Scaled measurement when only P/D counts changed

Starts when the other session sends the commit that adds `backend/app/services/capacity_scaling.py`. Cherry-pick it first and take the function name and arguments from that file.

**Files:** the Task 1 and Task 2 files.

- [ ] **Step 1: Write the failing tests**: 3 and 2 measured, recipe now 6 and 4, rates doubled with `scaling` holding the measured and current counts and the measured rates; any other setting changed as well, none; a measurement at the current counts hides the scaled one; the mark stays absent; a change the rule refuses to scale, none.
- [ ] **Step 2: Run them, expect failure.**
- [ ] **Step 3: Implement** by comparing settings without the two `replicas` fields when the exact comparison fails and both sides are P/D, then calling the shared rule.
- [ ] **Step 4: Show it** with a "환산" badge, both counts and the measured rates; extend the Playwright script.
- [ ] **Step 5: Run every check from Tasks 1 and 2, then commit** `feat(recipes): scale a P/D measurement when only the pool counts changed`.
