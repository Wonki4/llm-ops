# Deployment Measured Capacity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The serving screens show each deployment's measured capacity and why evidence is missing or stale, and a measurement survives a replica-count change by scaling its rates.

**Architecture:** The deployment-level part of the existing judgement `eligible_capacity` moves into a new pure module, `backend/app/services/deployment_capacity.py`, which also returns a rejection reason and scales rates when only the replica count changed. `eligible_capacity` calls it and adds only the alias condition, so the limit proposal and the serving screens share one judgement. Two read-only endpoints under `/api/model-deployments` feed a card on the deployment detail page and a column on the deployment list. Nothing is stored: capacity is derived on every read.

**Tech Stack:** FastAPI, SQLAlchemy async, pytest (`asyncio_mode = "auto"`), Next.js 16, React Query, next-intl.

**Spec:** `docs/superpowers/specs/2026-11-30-deployment-capacity-design.md`

## Global Constraints

- One deployment-level judgement: `deployment_evidence` in `app/services/deployment_capacity.py`. No second judgement anywhere.
- `eligible_capacity(run, dep, connections)` returns the same result as today when no scaling applies (plus the two new keys `measured_rates` and `scaling`). Assertions in existing tests stay as they are; only monkeypatch targets may move to the new module.
- Serving screens show raw RPM, input TPM, output TPM. No reserve, no token accounting, no alias condition there.
- Replica scaling: proportional when only the replica count changed; scaling up without the portal router is discounted by the portal setting `capacity_no_affinity_discount_percent` (default 20, range 0-90, stored in `custom_portal_settings`, editable from the settings screen without a redeploy); no upward bonus for affinity routing; disaggregated (P/D) serving is never scaled.
- A scaled value is always labelled as scaled, with its measured replica count.
- The recipe estimate is reference only: shown only where there is no valid measurement, labelled as such with its assumed workload, never passed to the limit proposal, never on the list, and reading it never starts a cluster job.
- The new endpoints are super user only, write nothing, and never call LiteLLM.
- Every "go measure" link points to `/admin/benchmarks/validations/new`. Ad-hoc benchmarks cannot run a capacity search.
- Translations: ko and en edited together, as text edits (the message files do not round-trip through a JSON dump). Verify with `json.load` and a ko/en key parity check.
- No new runtime dependencies.
- Backend commands run from `backend/` with the main checkout's venv: `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest ...`.
- Branch: PR #302 (`claude/serving-k8s-scope`) is open and this work edits the deployment list and detail pages that PR changed. Build on that branch tip, and open the PR against `main` only after #302 merges, to avoid a stacked PR.
- Commit messages end with `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`. Do not push.

## Review Focus

1. Replicas changed together with anything else (image, GPU, args): no scaling, `config_changed`.
2. Scaled up but not every replica ready: `not_ready`, no capacity number.
3. A run recorded before snapshots carried `replicas`: not scalable, `config_changed`, no crash.
4. Deployment with no capacity-search run at all: status `none`, list column shows "—", detail card shows the validation link.
5. Model metadata not cached yet: the estimate reports unavailable, the card still shows its measured part, and no metadata job starts.
6. The capacity list request fails: the deployment list still renders, the column shows "—".

## File Structure

| File | Change |
|---|---|
| `backend/app/services/deployment_capacity.py` | new: `measurement_matches`, `matches_at_replicas`, `replica_scaling`, `deployment_evidence`, `deployment_capacity_summary` |
| `backend/app/services/capacity_identity.py` | `replicas` override on `deployment_identity` |
| `backend/app/api/model_demand.py` | `capacity_evidence`; `eligible_capacity` delegates; `capacities` passes the discount |
| `backend/app/api/portal_settings.py` | the discount setting: key, default, helper, request field, output |
| `backend/app/api/model_deployments.py` | `GET /capacity`, `GET /{deployment_id}/capacity`, `GET /{deployment_id}/capacity-estimate` |
| `backend/tests/test_deployment_capacity.py` | new |
| `backend/tests/test_model_demand.py` | patch targets; alias reason test |
| `backend/tests/test_portal_settings_capacity.py` | new |
| `frontend/src/components/deployment-capacity.tsx` | new card, with the reference estimate section |
| `frontend/src/hooks/use-api.ts`, `frontend/src/types/index.ts` | hooks and types |
| `frontend/src/app/(app)/admin/deployments/[id]/page.tsx` | mount the card |
| `frontend/src/app/(app)/admin/deployments/page.tsx` | capacity column |
| `frontend/src/app/(app)/admin/benchmarks/validations/[id]/page.tsx` | notice |
| `frontend/src/components/model-demand.tsx` | "환산" marker on scaled baselines |
| `frontend/src/components/allocation-policies.tsx` | discount input |
| `frontend/messages/ko.json`, `frontend/messages/en.json` | new keys |

---

### Task 1: Deployment-level judgement with rejection reasons

**Files:**
- Create: `backend/app/services/deployment_capacity.py`, `backend/tests/test_deployment_capacity.py`
- Modify: `backend/app/api/model_demand.py` (`measurement_matches`, `eligible_capacity`), `backend/tests/test_model_demand.py`

**Interfaces:**
- Produces, in `app/services/deployment_capacity.py` (imported in tests as `dc`):
  - `DEFAULT_NO_AFFINITY_DISCOUNT = 20.0`
  - `measurement_matches(run, dep) -> bool` (moved unchanged from `app/api/model_demand.py`)
  - `deployment_evidence(run, dep, discount_percent: float = DEFAULT_NO_AFFINITY_DISCOUNT) -> tuple[dict | None, str | None]`. Eligible: `({"rates": ..., "measured_rates": ..., "scaling": None}, None)`. Otherwise `(None, reason)`.
  - Reasons, checked in this order: `config_changed`, `unconfirmed`, `not_ready`, `superseded`, `snapshot_changed`. These are the existing conditions of `eligible_capacity` up to and including the snapshot comparison, with the first combined `if` split into `config_changed` (`not measurement_matches`) and `unconfirmed` (scope, confirmed, rates).
- Produces, in `app/api/model_demand.py`:
  - `capacity_evidence(run, dep, connections, discount_percent=DEFAULT_NO_AFFINITY_DISCOUNT) -> tuple[dict | None, str | None]`: calls `deployment_evidence`, then applies the existing alias matching; no exclusive alias gives `(None, "alias_shared")`. The entry is today's `eligible_capacity` dict with `rates` taken from the evidence, plus `measured_rates` and `scaling`.
  - `eligible_capacity(run, dep, connections, discount_percent=DEFAULT_NO_AFFINITY_DISCOUNT)` returns `capacity_evidence(...)[0]`.

- [ ] **Step 1: Share the test setup.** In `backend/tests/test_model_demand.py`, extract the `dep`/`run`/`result`/`rows` construction of `test_baseline_requires_isolation_and_exclusive_live_routes` into a module-level `_capacity_case(monkeypatch) -> (dep, run, result, rows)`. Give `dep` an `aggregated_router=None` attribute. Patch `dc.measurement_matches` instead of `api.measurement_matches`. The existing test keeps every assertion.
- [ ] **Step 2: Write the failing tests.** In `backend/tests/test_deployment_capacity.py`, importing `_capacity_case` from `tests.test_model_demand`:

```python
def test_evidence_names_the_first_failed_condition(monkeypatch):
    dep, run, result, rows = _capacity_case(monkeypatch)
    entry, reason = dc.deployment_evidence(run, dep)
    assert reason is None and entry["scaling"] is None
    assert entry["rates"] == entry["measured_rates"] == {"rpm": 6, "input_tpm": 600000, "output_tpm": 6000}

    monkeypatch.setattr(dc, "measurement_matches", lambda run, dep: False)
    assert dc.deployment_evidence(run, dep) == (None, "config_changed")
    monkeypatch.setattr(dc, "measurement_matches", lambda run, dep: True)

    result["confirmed"] = False
    assert dc.deployment_evidence(run, dep) == (None, "unconfirmed")
    result["confirmed"] = True
    result["scope"] = "endpoint"
    assert dc.deployment_evidence(run, dep) == (None, "unconfirmed")
    result["scope"] = "deployment"

    dep.status = "Updating"
    assert dc.deployment_evidence(run, dep) == (None, "not_ready")
    dep.status = "Ready"
    dep.replicas = 2  # ready_replicas stays 1
    assert dc.deployment_evidence(run, dep) == (None, "not_ready")
    dep.replicas = 1

    run.ephemeral = False
    assert dc.deployment_evidence(run, dep) == (None, "superseded")
    run.ephemeral = True

    run.serving_snapshot["image"] = "old"
    assert dc.deployment_evidence(run, dep) == (None, "snapshot_changed")
```

In `backend/tests/test_model_demand.py`:

```python
def test_capacity_evidence_adds_only_the_alias_condition(monkeypatch):
    dep, run, result, rows = _capacity_case(monkeypatch)
    entry, reason = api.capacity_evidence(run, dep, rows)
    assert reason is None and entry["aliases"] == ["a", "b"]
    assert entry == api.eligible_capacity(run, dep, rows)
    assert api.capacity_evidence(run, dep, [rows[2], rows[3]]) == (None, "alias_shared")
    assert api.capacity_evidence(run, dep, []) == (None, "alias_shared")
    run.serving_snapshot["image"] = "old"
    assert api.capacity_evidence(run, dep, rows) == (None, "snapshot_changed")
```

- [ ] **Step 3: Run them.** `pytest tests/test_deployment_capacity.py tests/test_model_demand.py -v`. Expected: the two new tests FAIL (names not defined).
- [ ] **Step 4: Implement** the module and the delegation. `deployment_capacity.py` imports `_serving_snapshot` from `app.api.benchmarks` lazily inside the function, as `eligible_capacity` does today.
- [ ] **Step 5: Run again.** Same command. Expected: every test that passed before still passes, the new ones pass. If an existing test compares a whole entry by equality, add the two new keys to its expected value and nothing else.
- [ ] **Step 6: Commit.** Message `Report why a capacity measurement no longer counts`.

---

### Task 2: Replica scaling of a measurement

**Files:**
- Modify: `backend/app/services/capacity_identity.py`, `backend/app/services/deployment_capacity.py`
- Test: `backend/tests/test_deployment_capacity.py`

**Interfaces:**
- Consumes: `deployment_evidence` (Task 1), `aggregated_router.enabled(dep)`, `pd_serving.is_pd(dep)`.
- Produces:
  - `deployment_identity(dep, replicas: int | None = None) -> str`: when `replicas` is given it replaces the `replicas` field in the hashed payload. Calls without it return exactly what they return today.
  - `matches_at_replicas(run, dep, replicas: int) -> bool`: the stored `_capacity_identity` equals `deployment_identity(dep, replicas=replicas)`; False when none is stored.
  - `replica_scaling(run, dep, discount_percent: float) -> dict | None`: `None` when not scalable; otherwise `{"measured_replicas": int, "replicas": int, "affinity": bool, "discount_percent": float, "factor": float}`.
  - `deployment_evidence` entries carry the scaling dict in `"scaling"` and `math.floor(rate * factor)` per dimension in `"rates"`.

Rules:

- `replica_scaling` returns a dict only when all hold: `not pd_serving.is_pd(dep)`; `measured = (run.serving_snapshot or {}).get("replicas")` is an `int >= 1`; `dep.replicas` is an `int >= 1` and differs from `measured`; `matches_at_replicas(run, dep, measured)`.
- `factor = dep.replicas / measured`. When `dep.replicas > measured` and `not aggregated_router.enabled(dep)`, multiply by `1 - discount_percent/100` and report that discount; in every other case `discount_percent` is `0`.
- First check of `deployment_evidence` becomes: `measurement_matches` (no scaling), else `replica_scaling` (scaled), else `config_changed`.
- When scaled, the serving-snapshot comparison skips the `replicas` key on both sides. The `not_ready` check is unchanged.

- [ ] **Step 1: Write the failing tests.**

```python
def test_identity_can_be_recomputed_at_the_measured_replica_count():
    from app.services.capacity_identity import deployment_identity

    two = SimpleNamespace(id="d", model_name="a", replicas=2, image="A")
    three = SimpleNamespace(id="d", model_name="a", replicas=3, image="A")
    assert deployment_identity(three) != deployment_identity(two)
    assert deployment_identity(three, replicas=2) == deployment_identity(two)
    three.image = "B"
    assert deployment_identity(three, replicas=2) != deployment_identity(two)


def _scaled_case(monkeypatch, *, measured, current, router=None, pd=False):
    dep, run, result, rows = _capacity_case(monkeypatch)
    run.serving_snapshot["replicas"] = measured
    dep.replicas = dep.ready_replicas = current
    dep.aggregated_router = router
    monkeypatch.setattr(dc, "measurement_matches", lambda run, dep: False)
    monkeypatch.setattr(dc, "matches_at_replicas", lambda run, dep, replicas: replicas == measured)
    monkeypatch.setattr(dc.pd_serving, "is_pd", lambda dep: pd)
    return dep, run, rows


def test_scaling_up_without_affinity_routing_is_discounted(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3)
    entry, reason = dc.deployment_evidence(run, dep)
    assert reason is None
    assert entry["measured_rates"] == {"rpm": 6, "input_tpm": 600000, "output_tpm": 6000}
    assert entry["rates"] == {"rpm": 14, "input_tpm": 1440000, "output_tpm": 14400}
    assert entry["scaling"] == {
        "measured_replicas": 1, "replicas": 3, "affinity": False, "discount_percent": 20,
        "factor": pytest.approx(2.4),
    }


def test_the_discount_is_the_callers_setting(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3)
    entry, _ = dc.deployment_evidence(run, dep, 0)
    assert entry["rates"]["rpm"] == 18 and entry["scaling"]["discount_percent"] == 0
    entry, _ = dc.deployment_evidence(run, dep, 50)
    assert entry["rates"]["rpm"] == 9 and entry["scaling"]["factor"] == pytest.approx(1.5)


def test_scaling_up_behind_the_portal_router_is_proportional(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3, router={"enabled": True})
    entry, _ = dc.deployment_evidence(run, dep)
    assert entry["rates"]["rpm"] == 18
    assert entry["scaling"]["affinity"] is True and entry["scaling"]["discount_percent"] == 0


def test_scaling_down_is_proportional_without_a_discount(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=4, current=2)
    entry, _ = dc.deployment_evidence(run, dep)
    assert entry["rates"] == {"rpm": 3, "input_tpm": 300000, "output_tpm": 3000}
    assert entry["scaling"]["discount_percent"] == 0 and entry["scaling"]["factor"] == pytest.approx(0.5)


def test_scaling_is_refused_when_more_than_replicas_changed_or_serving_is_disaggregated(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3)
    monkeypatch.setattr(dc, "matches_at_replicas", lambda run, dep, replicas: False)
    assert dc.deployment_evidence(run, dep) == (None, "config_changed")
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3, pd=True)
    assert dc.deployment_evidence(run, dep) == (None, "config_changed")
    dep, run, _ = _scaled_case(monkeypatch, measured=None, current=3)
    assert dc.deployment_evidence(run, dep) == (None, "config_changed")


def test_scaled_capacity_still_requires_every_replica_ready(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3)
    dep.ready_replicas = 2
    assert dc.deployment_evidence(run, dep) == (None, "not_ready")


def test_the_limit_proposal_sees_the_scaled_rates(monkeypatch):
    dep, run, rows = _scaled_case(monkeypatch, measured=1, current=3)
    entry = api.eligible_capacity(run, dep, rows)
    assert entry["rates"]["rpm"] == 14 and entry["scaling"]["measured_replicas"] == 1
```

- [ ] **Step 2: Run them.** `pytest tests/test_deployment_capacity.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** the identity override, `matches_at_replicas`, `replica_scaling`, and the wiring in `deployment_evidence`.
- [ ] **Step 4: Run.** `pytest tests/test_deployment_capacity.py tests/test_model_demand.py tests/test_capacity_search.py -v`. Expected: all previously passing tests pass, new ones pass.
- [ ] **Step 5: Commit.** Message `Keep a capacity measurement when only the replica count changes`.

---

### Task 3: Discount setting, editable from the settings screen

**Files:**
- Modify: `backend/app/api/portal_settings.py`, `backend/app/api/model_demand.py` (`capacities`), `frontend/src/components/allocation-policies.tsx`, `frontend/src/types/index.ts`, `frontend/messages/ko.json`, `frontend/messages/en.json`
- Test: `backend/tests/test_portal_settings_capacity.py`

**Interfaces:**
- Produces, in `app/api/portal_settings.py` (imported in tests as `ps`): `NO_AFFINITY_DISCOUNT_KEY = "capacity_no_affinity_discount_percent"`; `async def no_affinity_discount(db) -> float` (stored value, or `DEFAULT_NO_AFFINITY_DISCOUNT` when unset, unparsable or outside 0-90); `UpdateSettingsRequest.capacity_no_affinity_discount_percent: float | None = Field(None, ge=0, le=90)`; the key in `get_settings` output as a float.
- `capacities(db, litellm, ...)` reads the setting once and passes it to `eligible_capacity`.

- [ ] **Step 1: Write the failing tests.**

```python
async def test_discount_defaults_to_20_and_reads_the_stored_value():
    assert await ps.no_affinity_discount(_db(None)) == 20.0
    assert await ps.no_affinity_discount(_db("35")) == 35.0
    assert await ps.no_affinity_discount(_db("not a number")) == 20.0
    assert await ps.no_affinity_discount(_db("150")) == 20.0


@pytest.mark.parametrize("value", [-1, 90.5, 100])
def test_discount_outside_0_to_90_is_rejected(value):
    with pytest.raises(ValidationError):
        ps.UpdateSettingsRequest(capacity_no_affinity_discount_percent=value)
```

`_db(value)` is a local helper returning an object whose awaited `execute(...)` result has `scalar_one_or_none() == value`.

- [ ] **Step 2: Run.** `pytest tests/test_portal_settings_capacity.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the setting and pass it through `capacities`.
- [ ] **Step 4: Add the input.** In `frontend/src/components/allocation-policies.tsx`, next to the default TPM/RPM inputs, a number input (`id="no-affinity-discount"`, min 0, max 90) bound to `capacity_no_affinity_discount_percent` and included in the existing save call. Add the field to the settings type. New `settings` keys: `noAffinityDiscount` ("친화 라우팅 없는 배포의 레플리카 환산 할인율 (%)" / "Replica scaling discount without affinity routing (%)") and `noAffinityDiscountHint` ("레플리카를 늘린 배포의 용량을 환산할 때 적용합니다. 저장하면 바로 반영됩니다." / "Applied when scaling capacity for a deployment whose replicas increased. Takes effect on save.").
- [ ] **Step 5: Check.** Backend: `pytest tests/test_portal_settings_capacity.py tests/test_model_demand.py -v`. Frontend, from `frontend/`: `npx tsc --noEmit`, `npx eslint src/components/allocation-policies.tsx`, and a Python one-liner that `json.load`s both message files and asserts equal flattened key sets. Expected: all clean.
- [ ] **Step 6: Commit.** Message `Let admins set the replica scaling discount`.

---

### Task 4: Deployment capacity endpoints

**Files:**
- Modify: `backend/app/services/deployment_capacity.py`, `backend/app/api/model_deployments.py`
- Test: `backend/tests/test_deployment_capacity.py`

**Interfaces:**
- Consumes: `deployment_evidence` (Tasks 1-2), `no_affinity_discount` (Task 3).
- Produces:
  - `deployment_capacity_summary(dep, runs: list, discount_percent: float = DEFAULT_NO_AFFINITY_DISCOUNT) -> dict`, pure. `runs` are that deployment's succeeded capacity-search runs, newest first.
  - `GET /api/model-deployments/capacity` returning `{"items": {"<deployment_id>": summary}}` for every deployment whose `validation_state` is not `candidate` or `retired`.
  - `GET /api/model-deployments/{deployment_id}/capacity` returning one summary; 404 for an unknown id.
  - Both `Depends(require_super_user)`. Declare `/capacity` before the `/{deployment_id}` routes, next to `/external`, so it is not captured as an id.

Summary keys, always all present: `status`, `reason`, `run_id`, `measured_at`, `measured_rates`, `rates`, `scaling`.

- First run where `deployment_evidence` returns an entry: `status` is `valid` when `entry["scaling"] is None`, else `scaled`; `rates`, `measured_rates`, `scaling` from the entry; `run_id = run.id`, `measured_at = run.created_at`; `reason` is `None`.
- Runs exist, none passes: `status = "stale"`, `reason`, `run_id`, `measured_at` from the newest run, the rest `None`.
- No runs: `status = "none"`, everything else `None`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_summary_uses_the_newest_passing_run(monkeypatch):
    dep, run, result, rows = _capacity_case(monkeypatch)
    newer = SimpleNamespace(**{**vars(run), "id": uuid4(), "serving_snapshot": {"image": "old"}})
    out = dc.deployment_capacity_summary(dep, [newer, run])
    assert (out["status"], out["reason"], out["run_id"]) == ("valid", None, run.id)
    assert out["rates"] == out["measured_rates"] == {"rpm": 6, "input_tpm": 600000, "output_tpm": 6000}
    assert out["scaling"] is None


def test_summary_distinguishes_stale_from_never_measured(monkeypatch):
    dep, run, result, rows = _capacity_case(monkeypatch)
    run.serving_snapshot["image"] = "old"
    stale = dc.deployment_capacity_summary(dep, [run])
    assert (stale["status"], stale["reason"], stale["run_id"]) == ("stale", "snapshot_changed", run.id)
    assert stale["rates"] is None and stale["measured_rates"] is None and stale["scaling"] is None
    assert dc.deployment_capacity_summary(dep, []) == {
        "status": "none", "reason": None, "run_id": None, "measured_at": None,
        "measured_rates": None, "rates": None, "scaling": None,
    }


def test_summary_marks_a_replica_scaled_measurement(monkeypatch):
    dep, run, _ = _scaled_case(monkeypatch, measured=1, current=3)
    out = dc.deployment_capacity_summary(dep, [run])
    assert out["status"] == "scaled" and out["rates"]["rpm"] == 14 and out["measured_rates"]["rpm"] == 6
    assert dc.deployment_capacity_summary(dep, [run], 0)["rates"]["rpm"] == 18


def test_capacity_route_is_declared_before_the_id_routes():
    from app.api.model_deployments import router

    paths = [r.path for r in router.routes]
    assert paths.index("/api/model-deployments/capacity") < paths.index("/api/model-deployments/{deployment_id}")
    assert "/api/model-deployments/{deployment_id}/capacity" in paths
```

- [ ] **Step 2: Run.** `pytest tests/test_deployment_capacity.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement `deployment_capacity_summary`.**
- [ ] **Step 4: Implement the endpoints.** Both load `CustomBenchmarkRun` rows with `status == "succeeded"` and a `capacity_search` result key for the deployment ids involved, ordered `created_at desc, id desc` (cap at 20 per deployment), read the discount with `no_affinity_discount(db)`, and return the summaries with ids and datetimes serialized the way `_serialize` in this file does.
- [ ] **Step 5: Run and lint.** `pytest tests/test_deployment_capacity.py tests/test_model_demand.py -v`, then `ruff check app/services/deployment_capacity.py app/api/model_deployments.py app/api/model_demand.py app/api/portal_settings.py tests/test_deployment_capacity.py`. Expected: tests pass, no new lint findings (one import-order warning in `model_deployments.py` predates this work).
- [ ] **Step 6: Commit.** Message `Expose each deployment's measured capacity`.

---

### Task 5: Reference estimate for unmeasured deployments

**Files:**
- Modify: `backend/app/services/deployment_capacity.py`, `backend/app/api/model_deployments.py`
- Test: `backend/tests/test_deployment_capacity.py`

**Interfaces:**
- Consumes: `deployment_estimate(db, dep, *, throughput_scenario=..., start_metadata=False)` from `app/services/recipe_capacity.py`; its `["throughput"]` value is the dict `estimate_throughput` returns (`status`, `reason`, `scope` of `"replica"` or `"pd_pair"`, and `rpm`, `input_tpm`, `output_tpm` as `[low, high]` or `None`).
- Produces:
  - `ESTIMATE_SCENARIO = {"input_tokens": 100_000, "output_tokens": 1_000, "concurrency": 8, "shared_prefix_percent": 90}` in `deployment_capacity.py` (the defaults of `SavedRecipeThroughputBody`).
  - `deployment_estimate_summary(throughput: dict, replicas: int, recipe_id=None) -> dict`, pure: `{"status", "reason", "scope", "replicas", "rpm", "input_tpm", "output_tpm", "scenario", "recipe_id"}`. When `status == "estimated"` and `scope == "replica"`, each `[low, high]` is multiplied by `replicas` and floored; with `scope == "pd_pair"` the values pass through unmultiplied. Any other status: the three ranges are `None`.
  - `GET /api/model-deployments/{deployment_id}/capacity-estimate` (super user): calls `deployment_estimate` with `ESTIMATE_SCENARIO` and `start_metadata=False`, returns the summary. It never starts a metadata job. An exception from the estimator returns `{"status": "unavailable", "reason": "estimate_failed", ...}` with null ranges, not a 500.

- [ ] **Step 1: Write the failing tests.**

```python
def test_estimate_is_multiplied_by_replicas_for_ordinary_serving():
    t = {"status": "estimated", "reason": None, "scope": "replica",
         "rpm": [60.5, 220], "input_tpm": [6050000, 22000000], "output_tpm": [60500, 220000]}
    out = dc.deployment_estimate_summary(t, 2, recipe_id="r1")
    assert out["rpm"] == [121, 440] and out["input_tpm"] == [12100000, 44000000]
    assert out["output_tpm"] == [121000, 440000]
    assert (out["status"], out["scope"], out["replicas"], out["recipe_id"]) == ("estimated", "replica", 2, "r1")
    assert out["scenario"] == {"input_tokens": 100000, "output_tokens": 1000, "concurrency": 8,
                               "shared_prefix_percent": 90}


def test_disaggregated_estimate_is_shown_per_pair():
    t = {"status": "estimated", "reason": None, "scope": "pd_pair",
         "rpm": [60, 220], "input_tpm": [6000000, 22000000], "output_tpm": [60000, 220000]}
    assert dc.deployment_estimate_summary(t, 3)["rpm"] == [60, 220]


def test_unavailable_estimate_has_no_numbers():
    t = {"status": "unavailable", "reason": "model_unknown", "scope": "replica",
         "rpm": None, "input_tpm": None, "output_tpm": None}
    out = dc.deployment_estimate_summary(t, 2)
    assert (out["status"], out["reason"]) == ("unavailable", "model_unknown")
    assert out["rpm"] is None and out["input_tpm"] is None and out["output_tpm"] is None


async def test_estimate_endpoint_never_starts_a_metadata_job(monkeypatch):
    from app.api import model_deployments as md

    seen = {}

    async def fake(db, dep, **kw):
        seen.update(kw)
        return {"throughput": {"status": "unavailable", "reason": "model_unknown", "scope": "replica",
                               "rpm": None, "input_tpm": None, "output_tpm": None}}

    monkeypatch.setattr(md, "deployment_estimate", fake)
    dep = SimpleNamespace(id=uuid4(), replicas=2, recipe_id=None)
    db = SimpleNamespace(get=AsyncMock(return_value=dep))
    out = await md.deployment_capacity_estimate(deployment_id=dep.id, user=None, db=db)
    assert seen["start_metadata"] is False and seen["throughput_scenario"] == dc.ESTIMATE_SCENARIO
    assert out["status"] == "unavailable"
```

Adjust the `db` stub to however the endpoint loads the row; the assertions on `start_metadata` and the scenario are what matter.

- [ ] **Step 2: Run.** `pytest tests/test_deployment_capacity.py -k estimate -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the constant, the summary and the endpoint (declared with the other `/{deployment_id}/...` routes).
- [ ] **Step 4: Run and lint.** `pytest tests/test_deployment_capacity.py -v` and `ruff check app/services/deployment_capacity.py app/api/model_deployments.py`. Expected: pass, no new findings.
- [ ] **Step 5: Commit.** Message `Offer a reference estimate where no measurement exists`.

---

### Task 6: Capacity on the deployment detail and list

**Files:**
- Create: `frontend/src/components/deployment-capacity.tsx`
- Modify: `frontend/src/hooks/use-api.ts`, `frontend/src/types/index.ts`, `frontend/src/app/(app)/admin/deployments/[id]/page.tsx`, `frontend/src/app/(app)/admin/deployments/page.tsx`, `frontend/messages/ko.json`, `frontend/messages/en.json`

**Interfaces:**
- Consumes: the two endpoints and summary shape from Task 4; the estimate endpoint and shape from Task 5.
- Produces: type `DeploymentCapacity` (the summary); hooks `useDeploymentCapacity(id: string)` (key `["model-deployments", id, "capacity"]`, 15 s refetch) and `useDeploymentCapacities()` (key `["model-deployments", "capacity"]`, returns `items`); component `DeploymentCapacityCard({ deploymentId }: { deploymentId: string })`. Using keys under `["model-deployments"]` means the existing replica and update mutations already refresh them.

- [ ] **Step 1: Add the `deploymentCapacity` namespace** to both message files (ko / en):

| key | ko | en |
|---|---|---|
| `title` | 측정 용량 | Measured capacity |
| `evidenceValid` | 유효 · {date} 측정 | Valid · measured {date} |
| `evidenceScaled` | 환산 · 레플리카 {measured}개로 측정, 현재 {current}개 기준 | Scaled · measured with {measured} replicas, now {current} |
| `scaledDiscount` | 친화 라우팅 없음으로 {percent}% 할인 | Discounted {percent}% for no affinity routing |
| `scaledNoAffinity` | 친화 라우팅 없음, 캐시 히트율에 따라 실제 용량이 낮을 수 있음 | No affinity routing; real capacity may be lower depending on cache hit rate |
| `rowMeasured` / `rowCurrent` | 측정값 / 현재 | Measured / Current |
| `colInputTpm` / `colOutputTpm` | 입력 TPM / 출력 TPM | Input TPM / Output TPM |
| `staleTitle` | 재측정이 필요합니다 | Re-measurement needed |
| `noneTitle` | 통과한 용량 측정이 없습니다. | There is no passed capacity measurement. |
| `startValidation` | 레시피 검증 시작 | Start a recipe validation |
| `viewMeasurement` | 측정 보기 | View measurement |
| `colCapacity` | 용량 (RPM) | Capacity (RPM) |
| `badgeScaled` / `badgeStale` | 환산 / 재측정 필요 | Scaled / Re-measure |
| `reason_config_changed` | 측정 이후 서빙 구성이 바뀌었습니다. | The serving configuration changed after the measurement. |
| `reason_unconfirmed` | 용량 탐색이 확정되지 않았습니다. | The capacity search was not confirmed. |
| `reason_not_ready` | 배포가 준비 상태가 아니거나 레플리카가 모두 뜨지 않았습니다. | The deployment is not ready or not all replicas are up. |
| `reason_superseded` | 현재 공개된 검증의 측정이 아닙니다. | The measurement is not from the currently published validation. |
| `reason_snapshot_changed` | 서빙 스냅샷이 측정 당시와 다릅니다. | The serving snapshot differs from the measured one. |
| `estimateTitle` | 레시피 추정 (참고용, 한도 근거 아님) | Recipe estimate (reference only, not a basis for limits) |
| `rowEstimate` | 추정 | Estimate |
| `estimateBasis` | 레플리카 {replicas}개 기준 · 입력 {input} / 출력 {output} 토큰, 동시성 {concurrency}, 공유 프리픽스 {prefix}% 가정 | For {replicas} replicas · assuming {input} input / {output} output tokens, concurrency {concurrency}, {prefix}% shared prefix |
| `estimateBasisPair` | prefill·decode 한 쌍 기준 · 입력 {input} / 출력 {output} 토큰, 동시성 {concurrency}, 공유 프리픽스 {prefix}% 가정 | Per prefill/decode pair · assuming {input} input / {output} output tokens, concurrency {concurrency}, {prefix}% shared prefix |
| `estimateUnavailable` | 추정할 수 없습니다. | No estimate available. |
| `viewRecipe` | 레시피에서 보기 | View in recipe |

- [ ] **Step 2: Implement `DeploymentCapacityCard`** (`data-testid="deployment-capacity"`), following the sketch in the spec:
  - `valid`: `evidenceValid`, one table row (`rowCurrent`) with RPM, input TPM, output TPM (`toLocaleString()`), and `viewMeasurement` linking to `/admin/benchmarks/<run_id>`.
  - `scaled`: `evidenceScaled`; then `scaledDiscount` when `scaling.discount_percent > 0`, or `scaledNoAffinity` when `!scaling.affinity && scaling.replicas > scaling.measured_replicas && scaling.discount_percent === 0`; two rows (`rowMeasured` from `measured_rates`, `rowCurrent` from `rates`).
  - `stale`: `staleTitle`, the `reason_*` sentence, `viewMeasurement`, and a link `startValidation` to `/admin/benchmarks/validations/new`.
  - `none`: `noneTitle` and the same validation link.
  - Query error: `<p role="alert">{error.message}</p>`.
  - Estimate section (`data-testid="capacity-estimate"`), rendered only for `stale` and `none`, fed by a new hook `useDeploymentCapacityEstimate(id, enabled)` (key `["model-deployments", id, "capacity-estimate"]`, enabled only in those two states, no refetch interval): `estimateTitle`, one row `rowEstimate` with each range as `low ~ high`, then `estimateBasis` (or `estimateBasisPair` when `scope === "pd_pair"`), and `viewRecipe` linking to `/admin/recipes/<recipe_id>` when `recipe_id` is set. When `status !== "estimated"`: `estimateUnavailable` only. While loading or on error the section is omitted; it must never hide or delay the measured part of the card.
- [ ] **Step 3: Mount it** on the detail page directly after the status card, only when `dep.validation_state` is not `candidate` or `retired`.
- [ ] **Step 4: Add the list column.** In `admin/deployments/page.tsx`, a `colCapacity` header after `colReplicas` (right aligned). Portal rows show `items[d.id]?.rates?.rpm` formatted, with a small outline badge `badgeScaled` for `scaled`; `stale` shows "—" with `badgeStale`; `none`, a missing entry, a failed capacities query, and external rows show "—" (`data-testid="capacity-cell"`). Bump the `colSpan` of the expanded pod row by one.
- [ ] **Step 5: Check.** From `frontend/`: `npx tsc --noEmit`; `npx eslint src/components/deployment-capacity.tsx "src/app/(app)/admin/deployments/page.tsx" "src/app/(app)/admin/deployments/[id]/page.tsx" src/hooks/use-api.ts`; `node --test tests/*.test.mjs`; ko/en key parity. Expected: clean (one eslint error in `src/app/login/page.tsx` predates this work and is not in this list).
- [ ] **Step 6: Look at it.** Rebuild the backend container from this branch, start `NEXT_PUBLIC_API_URL=http://localhost:8002 BACKEND_INTERNAL_URL=http://localhost:8002 npx next dev --webpack -p 3100` (Turbopack fails in this worktree), sign in as the test admin. Expected: `/admin/deployments` shows the column with "—" for unmeasured deployments; a deployment detail shows the card in the `none` state with the validation link and, below it, the estimate section (numbers, or "추정할 수 없습니다"); a deployment published by a capacity-search validation, if one exists locally, shows numbers, and changing its replicas turns the card to `scaled` once all replicas are ready. Say plainly which of these states could not be exercised locally.
- [ ] **Step 7: Commit.** Message `Show measured capacity on the deployment screens`.

---

### Task 7: Validation notice and the simulator's scaled marker

**Files:**
- Modify: `frontend/src/app/(app)/admin/benchmarks/validations/[id]/page.tsx` (the `job.status === "succeeded" && final` section), `frontend/src/components/model-demand.tsx`, `frontend/messages/ko.json`, `frontend/messages/en.json`

**Interfaces:**
- Consumes: `job.conditions.capacity_search`; baseline entries now carrying `scaling` (Task 2).

- [ ] **Step 1: Add keys.** `recipeValidation.noCapacityEvidence`: "이 검증은 용량 탐색 없이 통과해 한도 근거가 되지 않습니다. 용량 탐색을 켠 레시피 검증을 실행하세요." / "This validation passed without a capacity search, so it is not a basis for limits. Run a recipe validation with capacity search enabled." `modelDemand.scaled`: "환산" / "Scaled".
- [ ] **Step 2: Edit the published section.** Below the existing link row, when `!job.conditions.capacity_search`, render `<p data-testid="no-capacity-evidence" className="text-sm">` with `noCapacityEvidence`.
- [ ] **Step 3: Mark scaled baselines.** In `model-demand.tsx`, add optional `scaling` to the baseline type and append `t("scaled")` to the label of a baseline whose `scaling` is not null.
- [ ] **Step 4: Check.** Same commands as Task 6 Step 5, with these two files in the eslint list.
- [ ] **Step 5: Look at it.** On :3100 open a succeeded validation without capacity search. Expected: the notice shows; a validation with capacity search does not show it.
- [ ] **Step 6: Commit.** Message `Tell admins when a validation gives no basis for limits`.
