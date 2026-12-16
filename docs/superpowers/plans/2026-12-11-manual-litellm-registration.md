# Manual LiteLLM Registration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A portal deployment reaches LiteLLM only when a person asks for it, under a call name they can change at that moment, and every registration made from a cluster serving can be seen and removed even after its serving is gone.

**Architecture:** A boolean `litellm_wanted` on the deployment row records the request. The reconciler registers a row only while the request stands, the row is Ready and it has no LiteLLM id, and re-reads the request under a row lock right before it registers. One API module owns asking, registering, re-registering and unregistering for admins and team operators. One function decides whether LiteLLM still has an entry, and every path that removes an entry uses it. The external serving list also returns the registration records that matched no scanned serving, marked `not_found` or `unknown`.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, pytest (`asyncio_mode = "auto"`), Next.js 16, React Query, next-intl.

**Spec:** `docs/superpowers/specs/2026-12-11-manual-litellm-registration-design.md`

## Global Constraints

- Column `custom_model_deployment.litellm_wanted`: boolean, not null, default false. Migration `072_deployment_litellm_wanted`, down revision `071_deployment_live_changes`.
- Registration state, the same three values in the API and the screens: `registered` when `litellm_model_id` is set; `requested` when `litellm_wanted` is true and there is no id; `none` otherwise. A missing or null flag counts as false.
- Every path that fills `litellm_model_id` also sets `litellm_wanted = True`.
- The reconciler only reads the cluster and never unregisters anything. Nothing unregisters by itself.
- "Removed from LiteLLM" has one meaning everywhere, `remove_entry` (Task 1): the delete call succeeded, or it failed and LiteLLM's model list no longer has the id. LiteLLM answers 400, not 404, for an id it does not have.
- Event types: `LitellmRegistered` and `LitellmRegisterFailed` as today, plus `LitellmUnregistered` (info).
- A catalog row is never deleted by these paths.
- The update path keeps swallowing a failed LiteLLM delete (`_unregister`). Not fixed here.
- Admin delete keeps its lenient cluster cleanup, team delete stays strict. Only the LiteLLM step becomes shared.
- Team endpoints expose `registration_state` only, never `litellm_model_id`.
- Translations: ko and en edited together as text edits, never by rewriting the files with `json.dumps`. Verify with `json.load` and a ko/en key parity check.
- No new runtime dependencies.
- `pytest` below means `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest -q -p no:cacheprovider`, run from `backend/`. Frontend commands run from `frontend/`. Start every shell command with an absolute `cd` to the worktree.
- Branch `claude/manual-litellm-registration`. Commit messages end with `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`. Do not push.
- Do not rebuild the user's compose stack, and do not change the database `litellm_portal_main`.

## Decisions This Plan Makes Beyond the Spec

1. The registration routes move out of `model_deployments.py` (1827 lines) into a new module `backend/app/api/deployment_registration.py`. Admin and team routes call the same three functions there.
2. A first registration uses the reconciler's deterministic id, so a repeated press or a lost reply adopts the entry already made. Re-registering a deployment that has an entry uses a fresh id: with unchanged values the deterministic id would equal the old id, and "create new, then delete old" would delete the entry it just made.
3. `DELETE` on a `requested` row records `LitellmUnregistered` with a "request cancelled" message. On a `none` row it changes nothing and records nothing.
4. For a P/D deployment the reconciler reads the router only when it is about to register, as today. So the router of a P/D deployment nobody asked to register is not read, and its "waiting for the router" message does not appear. A routed single pool keeps reading its router every pass, because there the router decides the status.
5. `same_name_connections` is `null` when LiteLLM cannot be read. The status call still answers.
6. If a re-registration cannot remove the old entry and then cannot take back the new one either, the 502 names the new entry's id. It shows up as a plain connection in the model's connections tab.
7. `scan_clusters` reports the scopes it could not scan through an optional out-parameter `failed`, so existing callers and the tests that mock it keep working.
8. The existing external unregister route is not changed: it removes the record even when the LiteLLM delete fails, and the leftover entry becomes a plain connection that the connections tab can delete.
9. The registration card's main button reads "LiteLLM 등록" while the deployment has no entry and "LiteLLM 재등록" once it has one.
10. Message key `deployAutoRegisterNote` becomes `deployRegistrationNote`, and `registersWhenReady` becomes `requestedWaiting`: a key that says "auto" must not carry text that says the opposite.

## Review Focus

1. A deployment made before the upgrade that has not reached Ready yet: it registers on Ready as it would have. Tests in Tasks 1 (migration) and 2.
2. A row registered by an old worker during the rollout (`litellm_model_id` set, `litellm_wanted` false): it reads as registered, can be unregistered, and an edit that drops its entry registers it again. Tests in Tasks 1, 3 and 4.
3. Register pressed twice, or pressed while the reconciler is registering: one LiteLLM entry. Tests in Tasks 2 and 3.
4. LiteLLM is down while someone unregisters a deployment whose serving is gone: nothing is recorded as removed, and a retry works. Tests in Tasks 1 and 3.
5. A cluster cannot be read when model management loads: its registrations show "확인 불가", never "클러스터에 없음", and can still be unregistered. Tests in Tasks 6 and 7.

## File Structure

| File | Change |
|---|---|
| `backend/migrations/versions/072_deployment_litellm_wanted.py` | new column, existing rows marked |
| `backend/app/db/models/custom_model_deployment.py` | `litellm_wanted` |
| `backend/app/services/litellm_registration.py` | `registration_state`, `remove_entry` |
| `backend/app/jobs/reconcile_deployments.py` | registers on request, every pass, after a locked re-read |
| `backend/app/api/deployment_registration.py` | new: status, register, unregister routes and their shared functions |
| `backend/app/api/model_deployments.py` | serializer fields; old route removed; update keeps the request; delete removes the entry |
| `backend/app/api/serving_access.py` | team state, team register and unregister, shared delete |
| `backend/app/services/validation_runtime.py` | publish sets the flag, retire clears it |
| `backend/app/services/external_servings.py` | failed scopes; `registrations_without_serving` |
| `backend/app/mcp/serving.py` | smoke reason by state |
| `backend/app/main.py` | include the new router |
| `frontend/src/lib/serving-registrations.ts` | new, pure: which rows each list shows |
| `frontend/src/components/deployment-register-dialog.tsx` | new dialog |
| `frontend/src/components/cluster-serving-registrations.tsx`, `litellm-registration-card.tsx` | lists, buttons |
| `frontend/src/app/(app)/admin/models/page.tsx` | mounts the new list |
| `frontend/src/components/team-serving.tsx`, `team-deployment-actions.tsx` | state, register, unregister |
| `frontend/src/components/deploy-from-recipe-dialog.tsx` | note |
| `frontend/src/types/index.ts`, `frontend/src/hooks/use-api.ts` | types, hooks |
| `frontend/messages/ko.json`, `frontend/messages/en.json` | copy |

---

### Task 1: Request flag, state and the removal rule

**Files:**
- Create: `backend/migrations/versions/072_deployment_litellm_wanted.py`, `backend/tests/test_registration_state.py`
- Modify: `backend/app/db/models/custom_model_deployment.py`, `backend/app/services/litellm_registration.py`, `backend/app/api/model_deployments.py:323-378` (`_serialize`)

**Interfaces:**
- Produces, in `app.services.litellm_registration`:
  - `registration_state(dep) -> str`: `"registered"`, `"requested"` or `"none"` by the rule in Global Constraints. Reads the flag with `getattr(dep, "litellm_wanted", False)`.
  - `async remove_entry(litellm: LiteLLMClient, model_id: str) -> bool`: `True` when LiteLLM no longer has the entry. Calls `delete_model`; on any exception calls `get_model_info` and answers whether the id is absent; a failed list read is `False`. Logs a warning on `False`.
- Produces: `CustomModelDeployment.litellm_wanted`; `_serialize` keys `litellm_wanted` (bool) and `registration_state`.

- [ ] **Step 1: Write the failing tests** in `backend/tests/test_registration_state.py`:

```python
import importlib.util
import pathlib
import types
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.litellm_registration import registration_state, remove_entry


@pytest.mark.parametrize(("model_id", "wanted", "state"), [
    ("m-1", True, "registered"), ("m-1", False, "registered"),  # an old worker's entry is still an entry
    (None, True, "requested"), (None, False, "none"), (None, None, "none"),
])
def test_registration_state(model_id, wanted, state):
    assert registration_state(types.SimpleNamespace(litellm_model_id=model_id, litellm_wanted=wanted)) == state


def test_registration_state_of_a_row_without_the_flag():
    assert registration_state(types.SimpleNamespace(litellm_model_id=None)) == "none"


def _litellm(delete=None, rows=()):
    client = MagicMock()
    client.delete_model = AsyncMock(side_effect=delete)
    listing = {"side_effect": rows} if isinstance(rows, Exception) else {"return_value": list(rows)}
    client.get_model_info = AsyncMock(**listing)
    return client


async def test_remove_entry_deleted():
    litellm = _litellm()
    assert await remove_entry(litellm, "m-1") is True
    litellm.get_model_info.assert_not_awaited()


async def test_remove_entry_that_litellm_no_longer_has():  # LiteLLM answers 400 for an unknown id
    assert await remove_entry(_litellm(RuntimeError("400"), [{"model_info": {"id": "other"}}]), "m-1") is True


async def test_remove_entry_that_is_still_listed():
    assert await remove_entry(_litellm(RuntimeError("500"), [{"model_info": {"id": "m-1"}}]), "m-1") is False


async def test_remove_entry_when_litellm_cannot_be_read():
    assert await remove_entry(_litellm(RuntimeError("down"), RuntimeError("down")), "m-1") is False


def test_serialized_deployment_carries_the_state():
    from app.api.model_deployments import _serialize
    from tests.test_storage_recipes_deployments import _dep_row

    asked = _serialize(_dep_row(litellm_wanted=True))
    assert (asked["litellm_wanted"], asked["registration_state"]) == (True, "requested")
    fresh = _serialize(_dep_row())  # an unsaved row has no value yet
    assert (fresh["litellm_wanted"], fresh["registration_state"]) == (False, "none")


def test_migration_072_marks_rows_made_under_automatic_registration():
    path = pathlib.Path(__file__).parents[1] / "migrations/versions/072_deployment_litellm_wanted.py"
    spec = importlib.util.spec_from_file_location("m072", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert (m.revision, m.down_revision) == ("072_deployment_litellm_wanted", "071_deployment_live_changes")
    calls = []
    m.op = types.SimpleNamespace(add_column=lambda t, c: calls.append((t, c)), execute=lambda s: calls.append(str(s)))
    m.upgrade()
    table, column = calls[0]
    assert (table, column.name, column.nullable) == ("custom_model_deployment", "litellm_wanted", False)
    # NOT IN alone skips rows whose validation_state is NULL, which is nearly all of them
    assert "validation_state IS NULL" in calls[1] and "'candidate'" in calls[1] and "'retired'" in calls[1]
```

- [ ] **Step 2: Run** `pytest tests/test_registration_state.py`. Expected: import error for `registration_state`.
- [ ] **Step 3: Implement.**
  - Migration in the style of `071_deployment_live_changes.py`: `add_column` with `sa.Boolean()`, `nullable=False`, `server_default=sa.false()`, then one `op.execute` that sets `litellm_wanted = true` where `validation_state IS NULL OR validation_state NOT IN ('candidate', 'retired')`. Downgrade drops the column. The docstring says why existing rows are marked: they were made when Ready meant registered.
  - Model: `litellm_wanted` next to `litellm_model_id`, with a comment giving its meaning and that it only matters while the id is null. Update the class docstring, which still says the worker registers once Ready.
  - The two functions, and the two serializer keys (`bool(getattr(d, "litellm_wanted", False))`).
- [ ] **Step 4: Run** the same command plus `tests/test_live_changes_storage.py tests/test_litellm_registration.py`. Expected: all pass.
- [ ] **Step 5: Commit** `Record whether a person asked for a deployment's LiteLLM registration`.

### Task 2: The reconciler registers on request, every pass

**Files:**
- Modify: `backend/app/jobs/reconcile_deployments.py:1-30, 289-305, 414-437, 464-475, 508-535`, `backend/tests/test_reconcile_pd.py` (`_dep`), `backend/tests/test_reconcile_resilience.py`
- Create: `backend/tests/test_reconcile_registration_request.py`

**Interfaces:**
- Consumes: `dep.litellm_wanted` (Task 1).
- Produces: `async _still_wanted(db, dep) -> bool`: `await db.refresh(dep, attribute_names=["litellm_wanted", "litellm_model_id"], with_for_update=True)`, then whether the request stands and there is still no id. The P/D pass already re-reads `pd_config` this way.
- `_registration_failed` also treats `LitellmUnregistered` as an outcome, so a failure after an unregistration is a new outage.

- [ ] **Step 1: Prepare the existing tests.** Add `litellm_wanted=True` to the defaults of `_dep` in `tests/test_reconcile_pd.py`; `_agg` in `tests/test_reconcile_resilience.py` is built on it. Delete `test_ready_deployment_unregistered_on_purpose_is_left_alone` from `tests/test_reconcile_resilience.py`: the rule it pinned is the one this task replaces.
- [ ] **Step 2: Write the failing tests** in `backend/tests/test_reconcile_registration_request.py`:

```python
"""Reconciler: only a deployment someone asked to register is registered, on any pass it is Ready."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.jobs import reconcile_deployments as rd
from tests.test_reconcile_pd import _db, _dep, _k8s, _obs, _stack
from tests.test_reconcile_resilience import _agg, _agg_k8s, _events

READY = dict(status="Ready", ready_replicas=2, service_cluster_ip="10.0.0.9")


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(rd, "send_deployment_event_notification", AsyncMock(return_value=False))
    monkeypatch.setattr(rd, "_ensure_catalog", AsyncMock())

    async def live_status(db, stack):
        return {"sync_status": "Synced", "health_status": stack._health, "status_message": None}

    monkeypatch.setattr(rd.llmd_stacks, "live_status", live_status)


def _litellm(created="m-1"):
    litellm = MagicMock()
    litellm.get_model_info = AsyncMock(return_value=[])
    litellm.create_model = AsyncMock(return_value={"model_info": {"id": created}})
    return litellm


def _refresh_setting(**values):
    async def refresh(row, **kw):
        for key, value in values.items():
            setattr(row, key, value)

    return AsyncMock(side_effect=refresh)


async def test_unrequested_ready_deployment_is_not_registered():
    dep, db, litellm = _agg(litellm_wanted=False), _db(), _litellm()
    transitions, registered = await rd._reconcile_aggregated(db, litellm, _agg_k8s(), dep)
    assert (transitions, registered) == (1, 0) and dep.status == "Ready" and dep.litellm_model_id is None
    litellm.create_model.assert_not_awaited()
    db.refresh.assert_not_awaited()  # no lock for a deployment nobody asked to register


async def test_unrequested_pd_deployment_is_not_registered_and_its_router_is_not_read():
    dep, db, litellm = _dep(litellm_wanted=False), _db(stack=_stack(host="r.example.com")), _litellm()
    await rd._reconcile_pd(db, litellm, _k8s(_obs(1, 1), _obs(2, 2)), dep)
    assert dep.status == "Ready" and dep.status_message is None and dep.litellm_model_id is None
    litellm.create_model.assert_not_awaited()
    db.get.assert_not_awaited()


async def test_request_made_while_already_ready_registers_on_the_next_pass():
    dep, db, litellm = _agg(**READY), _db(), _litellm()
    transitions, registered = await rd._reconcile_aggregated(db, litellm, _agg_k8s(), dep)
    assert (transitions, registered) == (0, 1) and dep.litellm_model_id == "m-1"
    assert _events(db) == ["LitellmRegistered"]


async def test_request_cancelled_during_the_pass_is_not_registered():
    dep, db, litellm = _agg(), _db(), _litellm()  # becomes Ready in this pass
    db.refresh = _refresh_setting(litellm_wanted=False)
    _, registered = await rd._reconcile_aggregated(db, litellm, _agg_k8s(), dep)
    assert registered == 0 and dep.litellm_model_id is None and _events(db) == ["StatusChanged"]
    litellm.create_model.assert_not_awaited()
    db.refresh.assert_awaited_once_with(
        dep, attribute_names=["litellm_wanted", "litellm_model_id"], with_for_update=True
    )


async def test_registration_made_by_the_api_during_the_pass_is_kept():
    dep, db, litellm = _agg(**READY), _db(), _litellm()
    db.refresh = _refresh_setting(litellm_model_id="api-id")
    _, registered = await rd._reconcile_aggregated(db, litellm, _agg_k8s(), dep)
    assert registered == 0 and dep.litellm_model_id == "api-id"
    litellm.create_model.assert_not_awaited()


async def test_pd_registers_although_no_pass_ever_saw_it_waiting_for_the_router():
    dep, db, litellm = _dep(**READY), _db(stack=_stack(host="r.example.com")), _litellm("pd-1")
    transitions, registered = await rd._reconcile_pd(db, litellm, _k8s(_obs(1, 1), _obs(2, 2)), dep)
    assert (transitions, registered) == (0, 1) and dep.litellm_model_id == "pd-1"


async def test_pd_request_cancelled_during_the_pass_is_not_registered():
    dep, db, litellm = _dep(), _db(stack=_stack(host="r.example.com")), _litellm()  # becomes Ready in this pass
    db.refresh = _refresh_setting(litellm_wanted=False)
    _, registered = await rd._reconcile_pd(db, litellm, _k8s(_obs(1, 1), _obs(2, 2)), dep)
    assert registered == 0 and dep.litellm_model_id is None
    litellm.create_model.assert_not_awaited()


async def test_an_unregistration_ends_a_recorded_failure():
    db = _db()
    await rd._registration_failed(db, _agg())
    params = db.scalar.await_args.args[0].compile().params
    outcomes = next(value for value in params.values() if isinstance(value, list | tuple))
    assert set(outcomes) == {"LitellmRegistered", "LitellmRegisterFailed", "LitellmUnregistered"}
```

- [ ] **Step 3: Run** `pytest tests/test_reconcile_registration_request.py`. Expected: all eight fail. The two unrequested ones and the two cancelled ones fail on a registration that should not happen, the last on the event types, the other three on a registration that does not happen or an id that is not kept.
- [ ] **Step 4: Implement** in both passes.
  - `wants_registration` also requires `getattr(dep, "litellm_wanted", False)`.
  - The attempt condition becomes `wants_registration and await _still_wanted(db, dep)` for a single pool and `wants_registration and api_base and await _still_wanted(db, dep)` for P/D. `transitioned`, `router_base`, `was_waiting` and `failed_before` no longer decide whether to attempt.
  - `_registration_failed(db, dep)` is read only after an attempt failed, and only to decide whether this failure gets a `LitellmRegisterFailed` event and an alert.
  - Rewrite the module docstring's item 5, and the docstrings of `_registration_failed` and `_reconcile_pd`, to the new rule.
- [ ] **Step 5: Run** `pytest tests/test_reconcile_registration_request.py tests/test_reconcile_pd.py tests/test_reconcile_resilience.py tests/test_reconcile_live_changes.py tests/test_legacy_resource_names.py`. Expected: all pass. A helper in those files that builds its own row and expects a registration gets `litellm_wanted=True`.
- [ ] **Step 6: Commit** `Register a deployment in LiteLLM only when someone asked for it`.

### Task 3: Status, register and unregister API

**Files:**
- Create: `backend/app/api/deployment_registration.py`, `backend/tests/test_deployment_registration_api.py`
- Modify: `backend/app/api/model_deployments.py:1341-1380` (remove `reregister_deployment`), `backend/app/main.py`, `backend/tests/test_litellm_registration.py`

**Interfaces:**
- Consumes: `registration_state`, `remove_entry` (Task 1); from `app.jobs.reconcile_deployments`: `_register_with_litellm`, `_router_target`, `_ensure_catalog`, `_record_event`; from `app.api.model_deployments`: `_deployment_or_404`, `_serialize`, `_litellm_name`, `require_validation_editable`. Call the reconciler's functions through the module (`reconcile_deployments._router_target(...)`), as `model_deployments.py` does: the tests patch them there.
- Produces, in `app.api.deployment_registration`:
  - `router = APIRouter(prefix="/api/model-deployments", tags=["model-deployments"])`
  - `class RegistrationRequest(BaseModel)`: `litellm_model_name: str | None = None`, validated with `_litellm_name`.
  - `async registration_target(db, dep) -> tuple[bool, str | None, str | None]`: `(ready, api_base, reason)`. Not Ready: `(False, None, f"Deployment is {dep.status}; only a Ready deployment can be registered")`. Routed (`aggregated_router.routed(dep)`) and the router is not ready: `(False, None, f"Router not ready: {reason}")`. Otherwise `(True, <router URL or None>, None)`.
  - `async register_deployment(db, litellm, dep, user, *, name: str | None = None, set_name: bool = False) -> str | None`: returns the reason the registration is waiting, `None` when registered. Raises 409 and 502 as below.
  - `async unregister_deployment(db, litellm, dep, user) -> None`.
  - `async registration_status(db, litellm, dep, name: str | None) -> dict`: the GET body of the spec.
- Routes: `GET`, `POST`, `DELETE` on `/{deployment_id}/litellm-registration`, super user only. `POST` and `DELETE` load the row with `_deployment_or_404(db, deployment_id, for_update=True)`; `GET` loads it without the lock and calls `require_validation_editable`. `POST` returns `{**_serialize(dep), "registration_reason": reason}`, `DELETE` returns `_serialize(dep)`.

Behaviour of `register_deployment`, in order:
1. `require_validation_editable(dep)`; read `registration_target`.
2. The deployment has an entry and is not ready: 409 with the reason. Nothing else happens, the name included.
3. Remember the row's `litellm_model_name`. When `set_name`, put `name` on the row (`None` means the deployment's own name).
4. No entry and not ready: set `litellm_wanted`, `updated_by`, flush, return the reason.
5. No entry and ready: `_register_with_litellm(..., api_base=api_base, idempotent=True)`. On `None` put the remembered name back and raise 502 `LiteLLM /model/new failed; check logs`.
6. An entry and ready: `_register_with_litellm(..., api_base=api_base)` for a fresh id, failure as in 5. Then `remove_entry` on the old id. If that is `False`: `remove_entry` on the new id, put the name back, raise 502 `Could not remove the previous LiteLLM entry; nothing was changed`, with ` The new entry <id> could not be removed either; delete it from the model's connections tab.` appended when the second removal also failed.
7. Success: set `litellm_model_id`, `litellm_wanted = True`, `updated_by`; `_ensure_catalog` under `litellm_name(dep)`; event `LitellmRegistered`, message `Registered as LiteLLM model id=<id> by <user_id>` or `Re-registered as …`; flush; return `None`.

Behaviour of `unregister_deployment`: `require_validation_editable`. State `none`: return. An id: `remove_entry`, and on `False` raise 502 `Could not remove the LiteLLM entry; nothing was changed` before touching the row. Then clear the id, set `litellm_wanted = False`, `updated_by`, record `LitellmUnregistered` (`Unregistered from LiteLLM (id=<id>) by <user_id>`, or `Registration request cancelled by <user_id>` when there was no id), flush. The deployment's status is not looked at.

`registration_status`: `suggested_name` is `litellm_name(dep)`; `model_name` is the stripped `name` or the suggestion; `ready`, `reason` and the router URL come from `registration_target`; `litellm_model` and `api_base` come from `registration_preview(dep, <router URL>)`, both `None` when the row cannot be previewed, as `get_deployment` already tolerates, and `api_base` is `None` for a routed deployment whose router is not ready; `same_name_connections` counts `get_model_info` rows whose `model_name` equals `model_name` and whose id is not this deployment's, `None` when the read fails.

- [ ] **Step 1: Update the existing tests** in `tests/test_litellm_registration.py`:
  - `test_reregister_requires_ready`: the row becomes `_agg(status="Pending", litellm_model_id="old-id", litellm_model_name="a")`, the request sends `{"litellm_model_name": "b"}`; still 409, `create_model` not awaited, and `row.litellm_model_name == "a"`.
  - `test_reregister_pd_waits_for_router` becomes `test_request_for_a_pd_deployment_waits_for_the_router`: 200, `registration_state == "requested"`, `"OutOfSync" in registration_reason`, `row.litellm_wanted is True`, `create_model` not awaited.
  - `test_reregister_creates_new_then_drops_old` and `test_reregister_failure_keeps_the_old_entry` stay as they are and must keep passing. The first one feeds `db.execute` exactly two results, the row and the catalog lookup, so a re-registration may not query anything else in between.
- [ ] **Step 2: Write the failing tests** in `backend/tests/test_deployment_registration_api.py`:

```python
"""Asking for, making and removing a portal deployment's LiteLLM registration."""

import uuid
from unittest.mock import AsyncMock, patch

from app.jobs import reconcile_deployments as rd
from app.services.litellm_registration import registration
from tests.test_litellm_registration import _agg
from tests.test_storage_recipes_deployments import _result

URL = "/api/model-deployments/{}/litellm-registration"


def _ready(**kw):
    return _agg(status="Ready", **kw)


def _events(mock_db):
    return [c.args[0].event_type for c in mock_db.add.call_args_list if getattr(c.args[0], "event_type", None)]


def _serve(mock_db, mock_litellm, row, *, created="new-id", listed=()):
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_litellm.get_model_info = AsyncMock(return_value=list(listed))
    mock_litellm.create_model = AsyncMock(return_value={"model_info": {"id": created}})
    mock_litellm.delete_model = AsyncMock(return_value={})


async def test_register_a_ready_deployment_under_an_edited_name(client_for_user, super_user, mock_db, mock_litellm):
    row = _ready()
    _serve(mock_db, mock_litellm, row)
    async with client_for_user(super_user) as client:
        resp = await client.post(URL.format(row.id), json={"litellm_model_name": "meta/Llama-3"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["registration_state"], body["registration_reason"]) == ("registered", None)
    assert (body["litellm_model_id"], body["litellm_model_name"]) == ("new-id", "meta/Llama-3")
    assert row.litellm_wanted is True and _events(mock_db) == ["LitellmRegistered"]
    kwargs = mock_litellm.create_model.await_args.kwargs
    assert kwargs["model_name"] == "meta/Llama-3" and kwargs["model_id"] == rd._registration_id(row, registration(row))


async def test_pressing_register_again_adopts_the_entry_made(client_for_user, super_user, mock_db, mock_litellm):
    row = _ready()
    made = rd._registration_id(row, registration(row))
    _serve(mock_db, mock_litellm, row, listed=[{"model_info": {"id": made}}])
    async with client_for_user(super_user) as client:
        resp = await client.post(URL.format(row.id))
    assert resp.json()["litellm_model_id"] == made
    mock_litellm.create_model.assert_not_awaited()


async def test_register_before_ready_records_the_request(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(status="Pending")
    _serve(mock_db, mock_litellm, row)
    async with client_for_user(super_user) as client:
        resp = await client.post(URL.format(row.id), json={"litellm_model_name": "team/llama"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["registration_state"] == "requested"
    assert resp.json()["registration_reason"] == "Deployment is Pending; only a Ready deployment can be registered"
    assert (row.litellm_wanted, row.litellm_model_name, row.litellm_model_id) == (True, "team/llama", None)
    mock_litellm.create_model.assert_not_awaited()
    assert _events(mock_db) == []


async def test_no_body_keeps_the_name_and_a_blank_name_goes_back_to_the_deployments(
    client_for_user, super_user, mock_db, mock_litellm
):
    row = _ready(litellm_model_name="kept")
    _serve(mock_db, mock_litellm, row)
    async with client_for_user(super_user) as client:
        await client.post(URL.format(row.id))
        assert mock_litellm.create_model.await_args.kwargs["model_name"] == "kept"
        row.litellm_model_id = None
        await client.post(URL.format(row.id), json={"litellm_model_name": "  "})
    assert mock_litellm.create_model.await_args.kwargs["model_name"] == "llama" and row.litellm_model_name is None


async def test_a_litellm_failure_changes_nothing(client_for_user, super_user, mock_db, mock_litellm):
    row = _ready(litellm_model_name="before")
    _serve(mock_db, mock_litellm, row)
    mock_litellm.create_model = AsyncMock(side_effect=RuntimeError("down"))
    async with client_for_user(super_user) as client:
        resp = await client.post(URL.format(row.id), json={"litellm_model_name": "after"})
    assert resp.status_code == 502
    assert (row.litellm_model_name, row.litellm_model_id, bool(row.litellm_wanted)) == ("before", None, False)


async def test_reregistering_marks_the_request(client_for_user, super_user, mock_db, mock_litellm):
    row = _ready(litellm_model_id="old-id")  # an entry made by an old worker: no flag
    _serve(mock_db, mock_litellm, row)
    async with client_for_user(super_user) as client:
        resp = await client.post(URL.format(row.id))
    assert resp.json()["litellm_model_id"] == "new-id" and row.litellm_wanted is True
    assert "model_id" not in mock_litellm.create_model.await_args.kwargs  # a fresh id, never the old one again


async def test_reregistering_takes_the_new_entry_back_when_the_old_one_stays(
    client_for_user, super_user, mock_db, mock_litellm
):
    row = _ready(litellm_model_id="old-id", litellm_model_name="before")
    _serve(mock_db, mock_litellm, row, listed=[{"model_info": {"id": "old-id"}}])
    deleted = []

    async def delete(model_id):
        deleted.append(model_id)
        if model_id == "old-id":
            raise RuntimeError("500")
        return {}

    mock_litellm.delete_model = AsyncMock(side_effect=delete)
    async with client_for_user(super_user) as client:
        resp = await client.post(URL.format(row.id), json={"litellm_model_name": "after"})
    assert resp.status_code == 502 and deleted == ["old-id", "new-id"]
    assert (row.litellm_model_id, row.litellm_model_name) == ("old-id", "before")


async def test_validation_attempts_are_refused(client_for_user, super_user, mock_db, mock_litellm):
    row = _ready(validation_state="candidate")
    _serve(mock_db, mock_litellm, row)
    async with client_for_user(super_user) as client:
        codes = [(await client.request(m, URL.format(row.id))).status_code for m in ("GET", "POST", "DELETE")]
    assert codes == [409, 409, 409]


async def test_unregister_works_for_a_missing_deployment(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(status="Missing", litellm_model_id="m-1", litellm_wanted=True)
    _serve(mock_db, mock_litellm, row)
    async with client_for_user(super_user) as client:
        resp = await client.delete(URL.format(row.id))
    assert resp.status_code == 200 and resp.json()["registration_state"] == "none"
    assert (row.litellm_model_id, row.litellm_wanted) == (None, False)
    mock_litellm.delete_model.assert_awaited_once_with("m-1")
    assert _events(mock_db) == ["LitellmUnregistered"]


async def test_unregister_accepts_an_entry_litellm_no_longer_has(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(status="Missing", litellm_model_id="stale", litellm_wanted=True)
    _serve(mock_db, mock_litellm, row)
    mock_litellm.delete_model = AsyncMock(side_effect=RuntimeError("400 not found in db"))
    async with client_for_user(super_user) as client:
        resp = await client.delete(URL.format(row.id))
    assert resp.status_code == 200 and row.litellm_model_id is None


async def test_unregister_failure_changes_nothing(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(litellm_model_id="m-1", litellm_wanted=True)
    _serve(mock_db, mock_litellm, row, listed=[{"model_info": {"id": "m-1"}}])
    mock_litellm.delete_model = AsyncMock(side_effect=RuntimeError("down"))
    async with client_for_user(super_user) as client:
        resp = await client.delete(URL.format(row.id))
    assert resp.status_code == 502
    assert (row.litellm_model_id, row.litellm_wanted) == ("m-1", True) and _events(mock_db) == []


async def test_cancelling_a_request_and_unregistering_nothing(client_for_user, super_user, mock_db, mock_litellm):
    asked, plain = _agg(status="Pending", litellm_wanted=True), _agg()
    async with client_for_user(super_user) as client:
        _serve(mock_db, mock_litellm, asked)
        assert (await client.delete(URL.format(asked.id))).json()["registration_state"] == "none"
        assert asked.litellm_wanted is False and _events(mock_db) == ["LitellmUnregistered"]
        _serve(mock_db, mock_litellm, plain)
        assert (await client.delete(URL.format(plain.id))).status_code == 200
    assert _events(mock_db) == ["LitellmUnregistered"]  # nothing to undo, nothing recorded
    mock_litellm.delete_model.assert_not_awaited()


async def test_status_suggests_the_name_and_counts_shared_names(client_for_user, super_user, mock_db, mock_litellm):
    row = _ready(litellm_model_id="own")
    names = [("shared", "a"), ("shared", "own"), ("other", "b")]
    _serve(mock_db, mock_litellm, row, listed=[{"model_name": n, "model_info": {"id": i}} for n, i in names])
    async with client_for_user(super_user) as client:
        resp = await client.get(URL.format(row.id), params={"name": " shared "})
    assert resp.json() == {
        "state": "registered", "suggested_name": "llama", "model_name": "shared",
        "litellm_model": "hosted_vllm//models/llama", "api_base": "https://h/v1",
        "ready": True, "reason": None, "same_name_connections": 1,
    }


async def test_status_of_a_routed_deployment_whose_router_is_not_ready(
    client_for_user, super_user, mock_db, mock_litellm
):
    row = _ready(serving_mode="pd", pd_config={"prefill": {"replicas": 1}, "decode": {"replicas": 1}},
                 router_stack_id=uuid.uuid4())
    _serve(mock_db, mock_litellm, row)
    mock_litellm.get_model_info = AsyncMock(side_effect=RuntimeError("down"))
    target = AsyncMock(return_value=(None, "router 'x' is OutOfSync/Progressing"))
    with patch("app.jobs.reconcile_deployments._router_target", target):
        async with client_for_user(super_user) as client:
            body = (await client.get(URL.format(row.id))).json()
    assert (body["state"], body["api_base"], body["ready"]) == ("none", None, False)
    assert body["reason"] == "Router not ready: router 'x' is OutOfSync/Progressing"
    assert body["same_name_connections"] is None
```

- [ ] **Step 3: Run** `pytest tests/test_deployment_registration_api.py tests/test_litellm_registration.py`. Expected: the new file fails (405 for GET and DELETE, the old rules for POST) except `test_a_litellm_failure_changes_nothing`, which the old route already satisfies and which guards the new one. The two updated tests fail.
- [ ] **Step 4: Implement** the module, delete `reregister_deployment` from `model_deployments.py`, and include the new router in `app/main.py` right after `model_deployments.router`.
- [ ] **Step 5: Run** the same command. Expected: all pass. `ruff check app/api/deployment_registration.py app/api/model_deployments.py --output-format concise`: clean.
- [ ] **Step 6: Commit** `Ask for, change and remove a deployment's LiteLLM registration`.

### Task 4: Paths that keep or drop a registration

**Files:**
- Modify: `backend/app/api/model_deployments.py:1321-1322` (`_apply_update`), `:1731-1769` (delete), `backend/app/api/serving_access.py:369-382`, `backend/app/services/validation_runtime.py:731-733, 811`, `backend/app/mcp/serving.py:203-213`
- Test: `backend/tests/test_litellm_registration.py`, `backend/tests/test_serving_operator.py`, `backend/tests/test_recipe_validations.py`, `backend/tests/test_mcp_serving_recovery.py`, new `backend/tests/test_deployment_delete_registration.py`

**Interfaces:**
- Consumes: `remove_entry`, `registration_state` (Task 1).
- Produces: `async remove_deployment(db, litellm, dep, *, strict_cleanup: bool = False) -> dict`. After the cluster objects, the router stack and `db.delete(dep)`, it removes the LiteLLM entry when the row has an id, and raises 502 `Could not remove the deployment's LiteLLM registration` when `remove_entry` is `False`. The raise rolls the row deletion back.

- [ ] **Step 1: Write the failing tests.**
  - `tests/test_litellm_registration.py`, modelled on `test_rename_drops_the_old_litellm_entry` right above it:

```python
async def test_an_edit_that_drops_the_entry_asks_for_it_again(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(litellm_model_id="old-id", status="Ready")  # no flag: registered by an old worker
    mock_db.execute = AsyncMock(return_value=_result(row))
    mock_db.refresh = AsyncMock(side_effect=_refresh)
    mock_litellm.delete_model = AsyncMock(return_value={})
    a, b, c = _patches(_k8s())
    with a, b, c:
        async with client_for_user(super_user) as client:
            resp = await client.put(f"/api/model-deployments/{row.id}", json={"litellm_model_name": "meta/Llama-3"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["registration_state"] == "requested" and row.litellm_wanted is True
```

  - `backend/tests/test_deployment_delete_registration.py`:

```python
"""Deleting a deployment takes its LiteLLM entry with it, on the admin path too."""

from unittest.mock import AsyncMock, MagicMock, patch

from tests.test_litellm_registration import _agg
from tests.test_storage_recipes_deployments import _result


async def _delete(client_for_user, super_user, mock_db, row, k8s):
    mock_db.execute = AsyncMock(return_value=_result(row))
    with patch("app.api.model_deployments.k8s_for_cluster", AsyncMock(return_value=k8s)):
        async with client_for_user(super_user) as client:
            return await client.delete(f"/api/model-deployments/{row.id}")


def _k8s(error=None):
    k8s = MagicMock()
    k8s.delete = AsyncMock(side_effect=error)
    return k8s


async def test_admin_delete_removes_the_litellm_entry(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(litellm_model_id="m-1")
    mock_litellm.delete_model = AsyncMock(return_value={})
    resp = await _delete(client_for_user, super_user, mock_db, row, _k8s())
    assert resp.status_code == 200, resp.text
    mock_litellm.delete_model.assert_awaited_once_with("m-1")
    mock_db.delete.assert_awaited_once_with(row)


async def test_admin_delete_still_removes_the_row_when_the_cluster_cannot_be_reached(
    client_for_user, super_user, mock_db, mock_litellm
):
    row = _agg(litellm_model_id="m-1")
    mock_litellm.delete_model = AsyncMock(return_value={})
    resp = await _delete(client_for_user, super_user, mock_db, row, _k8s(RuntimeError("unreachable")))
    assert resp.status_code == 200, resp.text
    mock_db.delete.assert_awaited_once_with(row)
    mock_litellm.delete_model.assert_awaited_once_with("m-1")


async def test_admin_delete_fails_when_the_entry_cannot_be_removed(client_for_user, super_user, mock_db, mock_litellm):
    row = _agg(litellm_model_id="m-1")
    mock_litellm.delete_model = AsyncMock(side_effect=RuntimeError("down"))
    mock_litellm.get_model_info = AsyncMock(return_value=[{"model_info": {"id": "m-1"}}])
    resp = await _delete(client_for_user, super_user, mock_db, row, _k8s())
    assert resp.status_code == 502


async def test_admin_delete_of_an_unregistered_deployment_does_not_call_litellm(
    client_for_user, super_user, mock_db, mock_litellm
):
    mock_litellm.delete_model = AsyncMock()
    resp = await _delete(client_for_user, super_user, mock_db, _agg(), _k8s())
    assert resp.status_code == 200
    mock_litellm.delete_model.assert_not_awaited()
```

  - `tests/test_serving_operator.py`, next to `test_delete_uses_only_scoped_registration`:

```python
async def test_delete_finishes_when_litellm_no_longer_has_the_entry(user_client, mock_db, mock_litellm, monkeypatch):
    import httpx

    app.dependency_overrides[serving_scopes] = lambda: [scope(None, "ns", "operator")]
    dep = _row(litellm_model_id="stale")
    mock_db.scalar.return_value = dep
    monkeypatch.setattr(deployments, "k8s_for_cluster", AsyncMock(return_value=AsyncMock()))
    request = httpx.Request("POST", "http://litellm/model/delete")
    missing = httpx.HTTPStatusError("400", request=request, response=httpx.Response(400, request=request))
    mock_litellm.delete_model = AsyncMock(side_effect=missing)  # what LiteLLM answers for an id it does not have
    mock_litellm.get_model_info = AsyncMock(return_value=[])
    assert (await user_client.delete(f"{BASE}/{dep.id}")).status_code == 200
```

  - `tests/test_recipe_validations.py`: in `test_publish_reuses_own_litellm_id_and_never_replaces_another_registration` add `assert dep.litellm_wanted is True`. Every existing test replaces `runtime.cleanup` with a mock, so retirement gets a test of the real function:

```python
async def test_cleanup_retires_the_deployment_and_drops_its_request(db, user, protocol, monkeypatch):
    job, _, attempt, dep = await prepared_attempt(db, user, protocol)
    dep.litellm_model_id, dep.litellm_wanted, dep.router_stack_id = "m-1", True, None
    attempt.state = {**attempt.state, "kv_observations": []}

    class Api:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    k8s = SimpleNamespace(delete=AsyncMock(), delete_job=AsyncMock(), _api_client=AsyncMock(return_value=Api()))
    pods = SimpleNamespace(list_namespaced_pod=AsyncMock(return_value=SimpleNamespace(items=[])))
    monkeypatch.setattr(runtime, "k8s_for_cluster", AsyncMock(return_value=k8s))
    monkeypatch.setattr(runtime.client, "CoreV1Api", lambda api: pods)
    monkeypatch.setattr(runtime, "asset_jobs", lambda *args: [])
    assert await runtime.cleanup(db, job, attempt, dep) is True
    assert (dep.validation_state, dep.litellm_model_id, dep.litellm_wanted) == ("retired", None, False)
```
  - `tests/test_mcp_serving_recovery.py`:

```python
@pytest.mark.parametrize(("wanted", "reason"), [
    (False, "Not registered in LiteLLM; register the deployment in model management"),
    (True, "Waiting for LiteLLM registration; check deployment events"),
])
async def test_smoke_says_why_an_unregistered_deployment_cannot_be_called(monkeypatch, wanted, reason):
    import types

    from app.mcp import serving

    dep = types.SimpleNamespace(litellm_model_id=None, litellm_wanted=wanted)
    monkeypatch.setattr(serving, "rollout_status", AsyncMock(return_value={"ready": True}))
    monkeypatch.setattr(serving.deployments, "_deployment_or_404", AsyncMock(return_value=dep))
    assert await serving.smoke("id", {}, None, None) == {"ok": False, "reason": reason}
```

- [ ] **Step 2: Run** the five files. Expected: the new tests fail (no `registration_state` change after an edit, `delete_model` never awaited on the admin path, 502 from the team path, the flag left set after retirement, the old smoke text). Two pass already and guard the change: the admin delete of an unregistered deployment, and the smoke reason for a requested one.
- [ ] **Step 3: Implement.**
  - `_apply_update`: after `_unregister(litellm, dep)` set `dep.litellm_wanted = True`. Fix the `update_deployment` docstring, which says "on the next Ready transition".
  - `remove_deployment` as in Interfaces. `delete_deployment` takes `litellm: LiteLLMClient = Depends(get_litellm_client)`. `team_delete` becomes the scope check plus `remove_deployment(db, litellm, dep, strict_cleanup=True)`.
  - `publish`: `dep.litellm_wanted = True` with the id. `cleanup`: `dep.litellm_wanted = False` with `dep.litellm_model_id = None`.
  - `smoke`: the two reasons above, chosen by `registration_state(dep)`.
- [ ] **Step 4: Run** the five files plus `tests/test_serving_access.py tests/test_mcp_tools.py tests/test_deployment_reapply.py`. Expected: all pass.
- [ ] **Step 5: Commit** `Keep a registration through an edit and remove it with the deployment`.

### Task 5: Team operators register their own deployments

**Files:**
- Modify: `backend/app/api/serving_access.py:190-203` (columns, summary), new routes after `team_delete`
- Test: `backend/tests/test_serving_operator.py`, `backend/tests/test_live_changes_storage.py`

**Interfaces:**
- Consumes: `register_deployment`, `unregister_deployment` (Task 3), `registration_state`, `litellm_name`.
- Produces:
  - `_DEPLOYMENT_COLUMNS` gains `Deployment.litellm_wanted` and `Deployment.litellm_model_id.is_not(None).label("litellm_registered")`. `deployment_summary` replaces both with `registration_state`.
  - `POST /api/serving/deployments/{deployment_id}/registration` returns `{"id", "registration_state", "registration_reason"}`.
  - `DELETE /api/serving/deployments/{deployment_id}/registration` returns `{"id", "registration_state"}`.
  - Both depend on `managed_deployment` and `get_current_user`, as `team_reapply` does, and take no body. `POST` first reads `litellm.get_model_info()`: an `httpx.HTTPError` is 502 `Could not check model name availability in LiteLLM`; another entry (an id other than this deployment's) with `model_name == litellm_name(dep)` is 409 `Model name is already in use`. Then `register_deployment(db, litellm, dep, user)`.

- [ ] **Step 1: Write the failing tests** in `tests/test_serving_operator.py`. Add `("POST", f"{BASE}/{RID}/registration", None)` and `("DELETE", f"{BASE}/{RID}/registration", None)` to the parameters of `test_viewer_has_no_operator_endpoints`, and `("POST", "/registration", None)`, `("DELETE", "/registration", None)` to those of `test_foreign_deployment_is_excluded_from_locked_lookup`. Then:

```python
def _operator(mock_db, mock_litellm, dep, listed=()):
    app.dependency_overrides[serving_scopes] = lambda: [scope(None, "ns", "operator")]
    mock_db.scalar.return_value = dep
    mock_litellm.get_model_info = AsyncMock(return_value=list(listed))
    mock_litellm.create_model = AsyncMock(return_value={"model_info": {"id": "t-1"}})
    mock_litellm.delete_model = AsyncMock(return_value={})


async def test_operator_registers_own_deployment_under_its_name(user_client, mock_db, mock_litellm, monkeypatch):
    from app.jobs import reconcile_deployments

    monkeypatch.setattr(reconcile_deployments, "_ensure_catalog", AsyncMock())
    dep = _row(status="Ready")
    _operator(mock_db, mock_litellm, dep)
    resp = await user_client.post(f"{BASE}/{dep.id}/registration", json={"litellm_model_name": "ignored"})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"id": str(dep.id), "registration_state": "registered", "registration_reason": None}
    assert mock_litellm.create_model.await_args.kwargs["model_name"] == dep.model_name


async def test_operator_request_waits_until_ready(user_client, mock_db, mock_litellm):
    dep = _row(status="Pending")
    _operator(mock_db, mock_litellm, dep)
    body = (await user_client.post(f"{BASE}/{dep.id}/registration")).json()
    assert body["registration_state"] == "requested" and "Pending" in body["registration_reason"]
    mock_litellm.create_model.assert_not_awaited()


async def test_operator_cannot_join_a_name_another_entry_uses(user_client, mock_db, mock_litellm):
    dep = _row(status="Ready")
    _operator(mock_db, mock_litellm, dep, listed=[{"model_name": dep.model_name, "model_info": {"id": "someone"}}])
    assert (await user_client.post(f"{BASE}/{dep.id}/registration")).status_code == 409
    mock_litellm.create_model.assert_not_awaited()
    assert not dep.litellm_wanted


async def test_operator_unregisters_own_deployment(user_client, mock_db, mock_litellm):
    dep = _row(litellm_model_id="own-id", litellm_wanted=True)
    _operator(mock_db, mock_litellm, dep)
    resp = await user_client.delete(f"{BASE}/{dep.id}/registration")
    assert resp.json() == {"id": str(dep.id), "registration_state": "none"}
    mock_litellm.delete_model.assert_awaited_once_with("own-id")
```

  In `tests/test_live_changes_storage.py`:

```python
def test_team_rows_expose_the_registration_state_and_not_the_id():
    keys = [c.key for c in serving_access._DEPLOYMENT_COLUMNS]
    assert "litellm_model_id" not in keys
    row = {"pd_status": None, "litellm_registered": False, "litellm_wanted": True, "model_name": "a"}
    out = serving_access.deployment_summary(row)
    assert out["registration_state"] == "requested"
    assert "litellm_registered" not in out and "litellm_wanted" not in out
```

- [ ] **Step 2: Run** `pytest tests/test_serving_operator.py tests/test_live_changes_storage.py`. Expected: the new tests fail with 404 or 405 and a missing key.
- [ ] **Step 3: Implement** the columns, the summary and the two routes.
- [ ] **Step 4: Run** the same command plus `tests/test_serving_access.py`. Expected: all pass.
- [ ] **Step 5: Commit** `Let team operators register and unregister their own deployments`.

### Task 6: External registrations whose serving was not found

**Files:**
- Modify: `backend/app/services/external_servings.py` (`scan_clusters`, `discover_servings`)
- Test: `backend/tests/test_external_servings.py`

**Interfaces:**
- Produces: `scan_clusters(targets, timeout=5.0, *, skip_unconfigured_portal=True, failed: set[tuple[str | None, str]] | None = None)`. Every target whose scan ended in an exception adds `(cluster_id, namespace)` to `failed`, the silently skipped missing default kubeconfig included.
- Produces: `discover_servings(...)["registrations_without_serving"]`, a list of `{"registration": serialize_registration(r), "cluster_id", "cluster_name", "namespace", "deployment_name", "state"}` for each registration record that matched no serving. With the record's scope `(cluster id as text or None, namespace)`:
  - the scope is not among the selected scopes: the record is left out;
  - the scope has a scan target and is not in `failed`: `"not_found"`;
  - otherwise, credentials that did not load included: `"unknown"`.
  - "Selected" means the second list `serving_namespace_scopes` returns, not the first: the first also holds every registration's scope.
  - `cluster_name` is the scope's `name` (`"default"` for the portal kubeconfig). Order: the order of the records.

- [ ] **Step 1: Write the failing tests** in `tests/test_external_servings.py`:

```python
async def test_scan_clusters_names_the_scopes_it_could_not_scan():
    failed = set()
    targets = [
        (None, "default", _fake_client(error=K8sNotConfigured("no kubeconfig")), "llm"),
        ("c1", "prod", _fake_client(error=RuntimeError("boom")), "team-a"),
        ("c2", "dev", _fake_client(deployments=[]), "team-b"),
    ]
    await scan_clusters(targets, failed=failed)
    assert failed == {(None, "llm"), ("c1", "team-a")}


def _reg(name, namespace="team-a"):
    reg = MagicMock()
    reg.id, reg.cluster_id, reg.namespace, reg.deployment_name = uuid.uuid4(), None, namespace, name
    reg.model_name, reg.api_base, reg.litellm_model_id = "llama-3-8b", "https://ext.example.com", f"id-{name}"
    return reg


async def _without_serving(client_for_user, super_user, mock_db, regs, scan, query=""):
    mock_db.execute = AsyncMock(side_effect=[_exec_result(regs), _exec_result([])])
    with patch("app.services.external_servings.scan_clusters", scan):
        async with client_for_user(super_user) as client:
            resp = await client.get(f"/api/model-deployments/external{query}")
    assert resp.status_code == 200, resp.text
    return resp.json()["registrations_without_serving"]


async def test_registration_whose_serving_is_gone_is_listed_as_not_found(client_for_user, super_user, mock_db):
    gone, live = _reg("gone-vllm"), _reg("ext-vllm")
    rows = await _without_serving(
        client_for_user, super_user, mock_db, [gone, live], AsyncMock(return_value=([_serving()], []))
    )
    assert [(r["deployment_name"], r["state"], r["cluster_id"], r["cluster_name"], r["namespace"]) for r in rows] == [
        ("gone-vllm", "not_found", None, "default", "team-a")
    ]
    assert rows[0]["registration"]["litellm_model_id"] == "id-gone-vllm"


async def test_registration_in_a_scope_that_could_not_be_scanned_is_unknown(client_for_user, super_user, mock_db):
    async def scan(targets, **kw):
        kw["failed"].add((None, "team-a"))
        return [], [{"cluster": "default", "namespace": "team-a", "message": "scan timed out after 5s"}]

    rows = await _without_serving(client_for_user, super_user, mock_db, [_reg("gone-vllm")], scan)
    assert [r["state"] for r in rows] == ["unknown"]


async def test_registration_whose_cluster_credentials_do_not_load_is_unknown(client_for_user, super_user, mock_db):
    with patch("app.services.external_servings.scan_targets", lambda scopes, errors=None: []):
        rows = await _without_serving(
            client_for_user, super_user, mock_db, [_reg("gone-vllm")], AsyncMock(return_value=([], []))
        )
    assert [r["state"] for r in rows] == ["unknown"]


async def test_registration_outside_the_selected_scope_is_left_out(admin_client, mock_db):
    rep = types.SimpleNamespace(id=uuid.uuid4(), name="primary", namespace="ml", is_default=True)
    mock_db.execute.side_effect = [_exec_result([_reg("gone-vllm")]), _exec_result([]), _exec_result([rep])]
    with patch("app.services.external_servings.scan_clusters", AsyncMock(return_value=([], []))):
        resp = await admin_client.get("/api/model-deployments/external?cluster=default&ns=other")
    assert resp.status_code == 200, resp.text
    assert resp.json()["registrations_without_serving"] == []
```
- [ ] **Step 2: Run** `pytest tests/test_external_servings.py`. Expected: the new tests fail on the unknown keyword and the missing key.
- [ ] **Step 3: Implement.** In `discover_servings` pass a fresh `failed` set to `scan_clusters`, and build the list from the selected scopes, the scan targets and `failed`. Update the two docstrings: the mapping row no longer disappears from view with its Deployment.
- [ ] **Step 4: Run** `pytest tests/test_external_servings.py tests/test_serving_overview.py`. Expected: all pass.
- [ ] **Step 5: Commit** `List external registrations whose serving was not found`.

### Task 7: Frontend rules, types and hooks

**Files:**
- Create: `frontend/src/lib/serving-registrations.ts`, `frontend/tests/serving-registrations.test.mjs`
- Modify: `frontend/src/types/index.ts` (`ModelDeployment`), `frontend/src/hooks/use-api.ts`

**Interfaces:**
- Produces, in `@/lib/serving-registrations` (pure, type-only imports, so the test can transpile it alone as `tests/live-changes.test.mjs` does):
  - `type RegistrationState = "none" | "requested" | "registered"`
  - `callName(dep): string`, `registrable(dep): boolean` (moved from `cluster-serving-registrations.tsx`)
  - `unregisteredDeployments<T>(deps: T[]): T[]`: registrable and not `registered`.
  - `pendingNote(dep): "requestedWaiting" | "requestedRetrying" | null`: a message key, `null` unless the state is `requested`.
  - `interface RegistrationRow { kind: "deployment" | "external"; id: string; callName: string; servingName: string; cluster: string; namespace: string; state: "missing" | "not_found" | "unknown" }`
  - `orphanRows(deps, orphans): RegistrationRow[]`: registrable portal deployments that are `registered` with status `Missing`, then the external records, each in input order. `cluster` is `cluster_id ?? "default"` for a deployment, as the list above it shows today, and `cluster_name` for an external record.
- Produces, in `use-api.ts`:
  - `interface ExternalRegistrationWithoutServing { registration: ExternalServingRegistration; cluster_id: string | null; cluster_name: string; namespace: string; deployment_name: string; state: "not_found" | "unknown" }` and `ExternalServingsResponse.registrations_without_serving`.
  - `interface DeploymentRegistrationStatus`: the GET body.
  - `useDeploymentRegistration(id: string | null, name: string)`: query key `["model-deployments", id, "litellm-registration", name]`, disabled without an id.
  - `useRegisterDeployment(id)`: takes the place of `useReregisterDeployment`, which Task 8 removes once its two callers have moved. `mutate(name?: string | null)`; the request has a body `{ litellm_model_name: name }` only when `name !== undefined`. Resolves to `ModelDeployment & { registration_reason: string | null }`.
  - `useUnregisterDeployment(id)`: `DELETE`.
  - Both mutations invalidate `model-deployments`, `model-connections`, `serving-overview` and `queryKeys.models`.
- `ModelDeployment` gains `litellm_wanted: boolean` and `registration_state: RegistrationState`.

- [ ] **Step 1: Write the failing test** `frontend/tests/serving-registrations.test.mjs`, loading the module the way `tests/live-changes.test.mjs` does:

```js
const dep = (over = {}) => ({
  id: "d1", model_name: "glm", litellm_model_name: null, namespace: "llm", cluster_id: null,
  status: "Ready", validation_state: null, registration_state: "none", ...over,
});

test("unregistered deployments leave out registered ones and validation attempts", () => {
  const rows = [
    dep(), dep({ id: "d2", registration_state: "requested" }), dep({ id: "d3", registration_state: "registered" }),
    dep({ id: "d4", validation_state: "candidate" }), dep({ id: "d5", validation_state: "published" }),
  ];
  assert.deepEqual(unregisteredDeployments(rows).map(d => d.id), ["d1", "d2", "d5"]);
});

test("a request says whether it waits for Ready or is being retried", () => {
  assert.equal(pendingNote(dep()), null);
  assert.equal(pendingNote(dep({ registration_state: "requested", status: "Pending" })), "requestedWaiting");
  assert.equal(pendingNote(dep({ registration_state: "requested" })), "requestedRetrying");
});

test("registrations without a serving: missing portal deployments, then external records as reported", () => {
  const deps = [
    dep({ registration_state: "registered", status: "Missing", litellm_model_name: "zai/glm" }),
    dep({ id: "d2", registration_state: "registered" }),
    dep({ id: "d3", registration_state: "requested", status: "Missing" }),
  ];
  const record = (id, model_name) => ({ id, model_name, api_base: "https://a", litellm_model_id: `m-${id}` });
  const orphans = [
    { registration: record("r1", "llama"), cluster_id: null, cluster_name: "default", namespace: "llm",
      deployment_name: "gone-vllm", state: "not_found" },
    { registration: record("r2", "qwen"), cluster_id: "c1", cluster_name: "prod", namespace: "team-a",
      deployment_name: "qwen-vllm", state: "unknown" },
  ];
  assert.deepEqual(orphanRows(deps, orphans), [
    { kind: "deployment", id: "d1", callName: "zai/glm", servingName: "glm", cluster: "default", namespace: "llm", state: "missing" },
    { kind: "external", id: "r1", callName: "llama", servingName: "gone-vllm", cluster: "default", namespace: "llm", state: "not_found" },
    { kind: "external", id: "r2", callName: "qwen", servingName: "qwen-vllm", cluster: "prod", namespace: "team-a", state: "unknown" },
  ]);
});
```

- [ ] **Step 2: Run** `node --test tests/serving-registrations.test.mjs`. Expected: fails, the module does not exist.
- [ ] **Step 3: Implement** the module, the types and the hooks. `useReregisterDeployment` and the two helpers in `cluster-serving-registrations.tsx` stay until Task 8.
- [ ] **Step 4: Run** `node --test tests/*.test.mjs` and `npx tsc --noEmit -p .`. Expected: all pass, no type errors.
- [ ] **Step 5: Commit** `Add the rules and hooks for registering deployments from model management`.

### Task 8: Model management screens

**Files:**
- Create: `frontend/src/components/deployment-register-dialog.tsx`
- Modify: `frontend/src/components/cluster-serving-registrations.tsx`, `frontend/src/components/litellm-registration-card.tsx`, `frontend/src/app/(app)/admin/models/page.tsx`, `frontend/messages/ko.json`, `frontend/messages/en.json`

**Interfaces:**
- Consumes: Task 7's module and hooks; `useModels()` for the call names offered in the dialog.
- Produces: `DeploymentRegisterDialog({ dep, onClose }: { dep: ModelDeployment | null; onClose: () => void })`; `RegistrationsWithoutServing()` exported from `cluster-serving-registrations.tsx`.
- Removes: `useReregisterDeployment` from `use-api.ts`, and the local `callName` and `registrable` in `cluster-serving-registrations.tsx`, which now come from `@/lib/serving-registrations`.

- [ ] **Step 1: The dialog** (`data-testid="deployment-register-dialog"`).
  - Name input (`data-testid="register-name"`), filled with `callName(dep)` whenever a different deployment is targeted, reset during render as `ExternalServingRegisterDialog` does. A `<datalist>` offers the model names from `useModels()`.
  - Reads `useDeploymentRegistration(dep.id, <trimmed input, 300 ms behind typing>)` and shows `litellm_model` and `api_base` ("—" when null).
  - `same_name_connections > 0`: the `deploymentRegisterShared` note. `ready === false`: the `deploymentRegisterWaits` note with the reason. Neither disables the submit button.
  - Submit (`data-testid="register-submit"`): `register.mutate(trimmed || null)`. On success close and toast `registerRequested` when the answer's state is `registered`, else `registerWaiting`. A failure shows the message inside the dialog.
- [ ] **Step 2: "미등록 서빙"** (`UnregisteredServings`). Rows are `unregisteredDeployments(...)`. State `none`: a "등록" button that opens the dialog, whatever the deployment's status. State `requested`: the `pendingNote` text and a "요청 취소" button (`data-testid="registration-cancel"`) that calls `useUnregisterDeployment`. External rows unchanged. The comment above the component loses its claim that deployments register by themselves.
- [ ] **Step 3: "서빙이 없는 등록"** (`RegistrationsWithoutServing`, `data-testid="registrations-without-serving"`). Rows are `orphanRows(deployments, externals.registrations_without_serving ?? [])`; nothing renders when there are none. Column headers: `callNameColumn`, `servingName`, `servingKind`, `location`, `registrationState`, `actions`. State labels `stateMissing`, `stateNotFound`, `stateUnknown`. The button unregisters with `useUnregisterDeployment(row.id)` for a deployment and `useUnregisterExternalServing` for an external record, after `unregisterConfirm`, or `unregisterUnknownConfirm` when the state is `unknown`. Mount it in `admin/models/page.tsx` right under `<UnregisteredServings />`.
- [ ] **Step 4: Connections tab** (`ModelServingRegistrations`). The "미등록" badge shows for state `none`; state `requested` shows the `pendingNote` text. After the live external servings, list `orphanRows([], <records whose registration.model_name is this model>)` as rows with the state badge and the same unregister button. The section also renders when only such records exist.
- [ ] **Step 5: The card** (`LitellmRegistrationCard`). Without an entry the header button reads `litellmRegister`, is enabled in any status and calls `register.mutate(undefined)` without a confirm. With an entry it stays "LiteLLM 재등록" with today's confirm and Ready rule. Add "등록 해제" (`data-testid="litellm-unregister"`), shown for `registered` and `requested`, behind `litellmUnregisterConfirm`.
- [ ] **Step 6: Messages**, ko and en together. `registersWhenReady` is renamed, the rest are new or reworded.

| Namespace · key | ko | en |
|---|---|---|
| `portalModels.unregisteredServingsHint` | 아직 LiteLLM에 등록하지 않은 클러스터 서빙입니다. 등록을 누르면 호출명을 정해 등록합니다. | Cluster servings not registered in LiteLLM yet. Press Register to choose the call name. |
| `portalModels.servingRegistrationsHint` | 이 호출명으로 등록되는 클러스터 서빙입니다. 여기서 호출명 변경, 재등록, 등록 해제를 합니다. | Cluster servings registered under this call name. Rename, re-register or unregister them here. |
| `portalModels.requestedWaiting` | Ready가 되면 등록됩니다 | Registers when Ready |
| `portalModels.requestedRetrying` | 등록을 다시 시도하는 중 | Retrying the registration |
| `portalModels.cancelRequest` | 요청 취소 | Cancel request |
| `portalModels.registerWaiting` | 등록을 요청했습니다. Ready가 되면 등록됩니다. | Registration requested. It registers when the deployment is Ready. |
| `portalModels.registrationsWithoutServing` | 서빙이 없는 등록 | Registrations without a serving |
| `portalModels.registrationsWithoutServingHint` | 뒤에 있는 서빙이 사라졌거나 확인되지 않는 LiteLLM 등록입니다. 요청은 여전히 이 등록으로 갑니다. 필요 없으면 해제합니다. | LiteLLM registrations whose serving is gone or could not be checked. Requests still go to them. Unregister the ones you no longer need. |
| `portalModels.callNameColumn` | 호출명 | Call name |
| `portalModels.registrationState` | 상태 | State |
| `portalModels.stateMissing` | 서빙 없음 | No serving |
| `portalModels.stateNotFound` | 클러스터에 없음 | Not in the cluster |
| `portalModels.stateUnknown` | 확인 불가 | Could not check |
| `portalModels.unregisterUnknownConfirm` | 클러스터를 확인하지 못했습니다. 서빙이 살아 있을 수 있습니다. {name}의 LiteLLM 등록을 해제할까요? | The cluster could not be checked, so the serving may still be running. Unregister {name} from LiteLLM? |
| `portalModels.deploymentRegisterTitle` | LiteLLM에 등록 | Register in LiteLLM |
| `portalModels.deploymentRegisterDesc` | {name} 배포를 LiteLLM에 등록합니다. 호출명은 바꿀 수 있습니다. | Registers the deployment {name} in LiteLLM. You can change the call name. |
| `portalModels.deploymentRegisterName` | 호출명 | Call name |
| `portalModels.deploymentRegisterModel` | LiteLLM에 전달될 모델 | Model sent to LiteLLM |
| `portalModels.deploymentRegisterBase` | 주소 | API base |
| `portalModels.deploymentRegisterShared` | 이 이름을 쓰는 연결이 {count}개 있습니다. 등록하면 요청을 나눠 받습니다. | {count} connection(s) already use this name. Once registered, requests are shared with them. |
| `portalModels.deploymentRegisterWaits` | 지금은 등록할 수 없습니다. {reason} Ready가 되면 등록됩니다. | Cannot register right now. {reason} It registers when the deployment is Ready. |
| `adminDeployments.litellmRegister` | LiteLLM 등록 | Register in LiteLLM |
| `adminDeployments.litellmUnregister` | 등록 해제 | Unregister |
| `adminDeployments.litellmUnregisterConfirm` | {name}의 LiteLLM 등록을 해제할까요? 이 배포로는 요청이 가지 않게 됩니다. | Unregister {name} from LiteLLM? Requests will no longer reach this deployment. |
| `adminDeployments.litellmUnregisterSuccess` | 등록을 해제했어요. | Unregistered. |

- [ ] **Step 7: Verify.** `npx tsc --noEmit -p .`: clean. `npx eslint` on the files this task and Task 7 touched: clean. `node --test tests/*.test.mjs`: all pass. Both message files load with `json.load` and have the same keys. `grep -rn "useReregisterDeployment\|registersWhenReady" src`: nothing.
- [ ] **Step 8: Commit** `Register and unregister cluster servings from model management`.

### Task 9: Team screen and the deploy note

**Files:**
- Modify: `frontend/src/components/team-serving.tsx`, `frontend/src/components/team-deployment-actions.tsx`, `frontend/src/components/deploy-from-recipe-dialog.tsx:295`, both message files

**Interfaces:**
- Consumes: `registration_state` on team rows and the two team routes (Task 5); `RegistrationState` (Task 7).

- [ ] **Step 1: State.** `Deployment` in `team-serving.tsx` and `ManagedDeployment` in `team-deployment-actions.tsx` gain `registration_state: RegistrationState`. `DeploymentTable` gets a `registration` column after `alias`, and the detail list a `registration` entry, both showing `registrationNone`, `registrationRequested` or `registrationRegistered`.
- [ ] **Step 2: Actions** in `OperatorDeploymentActions`, through one mutation on `url + "/registration"` that refreshes the deployment queries. `none`: "LiteLLM에 등록" (`POST`). `requested`: "요청 취소" (`DELETE`). `registered`: "등록 해제" (`DELETE`) behind `unregisterConfirm`. There is no name input. Errors show in the section's existing alert.
- [ ] **Step 3: Deploy note.** Rename the key `deployAutoRegisterNote` to `deployRegistrationNote` and the test id to `deploy-registration-note`.
- [ ] **Step 4: Messages.**

| Namespace · key | ko | en |
|---|---|---|
| `deployRegistrationNote`, in the namespace `deployAutoRegisterNote` was in | 배포만 만듭니다. LiteLLM 등록은 모델 관리에서 합니다. | This only creates the deployment. Register it in LiteLLM from model management. |
| `teamServing.registration` | LiteLLM 등록 | LiteLLM registration |
| `teamServing.registrationNone` | 미등록 | Not registered |
| `teamServing.registrationRequested` | 등록 대기 | Waiting to register |
| `teamServing.registrationRegistered` | 등록됨 | Registered |
| `teamServing.registerDeployment` | LiteLLM에 등록 | Register in LiteLLM |
| `teamServing.cancelRegistration` | 요청 취소 | Cancel request |
| `teamServing.unregisterDeployment` | 등록 해제 | Unregister |
| `teamServing.unregisterConfirm` | {name}의 LiteLLM 등록을 해제할까요? | Unregister {name} from LiteLLM? |

- [ ] **Step 5: Verify.** `grep -rn "자동 등록\|automatically" frontend/messages` shows only the user sign-up lines. `tsc`, `eslint` on the touched files, the node tests and the key parity check as in Task 8: clean.
- [ ] **Step 6: Commit** `Show and change a deployment's registration on the team screen`.

### Task 10: Whole-change verification

- [ ] **Step 1: Backend suite.** `pytest --deselect tests/test_keys.py --deselect tests/test_teams.py --deselect tests/test_team_requests.py --deselect tests/test_me.py --deselect tests/e2e/test_budget_search.py`. Expected: no failure that the same command does not show on `origin/main`. `ruff check` on every backend file this branch changed: clean.
- [ ] **Step 2: Frontend.** `node --test tests/*.test.mjs`, `npx tsc --noEmit -p .`, `npx eslint` on the changed files, `npx next build --webpack`. Expected: clean.
- [ ] **Step 3: A real database.** Start a throwaway Postgres in the scratchpad with `pgserver`, as the verification notes describe, and point `APP_DATABASE_URL` at it. Nothing here touches the user's stack.
  - `alembic upgrade 071_deployment_live_changes`, insert four deployment rows (`validation_state` null, `candidate`, `retired`, `published`), `alembic upgrade head`. Expected flags: true, false, false, true. A row inserted afterwards: false.
  - With a real `AsyncSession` and a stand-in LiteLLM client: `register_deployment` on a Ready row, flush, `_serialize`. Then `unregister_deployment`, flush, `_serialize`. Expected: no lazy-load error, states `registered` then `none`.
  - On the same session, `_still_wanted` on a row whose status was changed but not flushed, after another connection committed `litellm_wanted = false`. Expected: `False`, and the unflushed status is still on the row.
  - `_registration_failed` with stored events `LitellmRegisterFailed` then `LitellmUnregistered`. Expected: `False`. With a second `LitellmRegisterFailed` after them: `True`.
  - If the migration chain does not run on an empty database, say so in the report, create the tables from the models for the session checks, and leave the migration's row rule to Task 1's test.
- [ ] **Step 4: The screens**, on `npx next dev --webpack -p 3100` with mocked `/api/proxy` responses and a dummy session cookie, as the verification notes describe. Mock three portal deployments (Ready and `none`, Pending and `requested`, Missing and `registered`), one unregistered external serving, and two records without a serving (`not_found`, `unknown`). Check:
  - "등록" opens the dialog with the suggested name; after editing it, the `POST` body carries the edited name.
  - A name that others use shows the shared-requests note and still submits.
  - "요청 취소" sends `DELETE` for the requested deployment.
  - "서빙이 없는 등록" shows three rows with "서빙 없음", "클러스터에 없음", "확인 불가", and unregistering the last one asks with the could-not-check text.
  - The connections tab of a model shows the card's "등록 해제".
- [ ] **Step 5: Report** what was run and what was not. Not covered by any step: a live LiteLLM, a real cluster, LiteLLM running several replicas, where the model list can lag behind a delete, and how long a register call waits when a reconciler pass holds the row's lock.
