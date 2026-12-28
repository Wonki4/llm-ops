# Budgets and Limits of Many People Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A super admin sees and changes the budgets and limits of tens of thousands of people on one screen, raises one person for the current period only, answers people's requests for more, and takes many people out of a group at once.

**Architecture:** `services/people_budgets.py` works out the fullest budget of each person from the portal's own spend tables when a screen asks for it. A raise for the current period is a row of its own that lies over whatever applies, in the screens and in the rules the gateways read. Requests have their own table and endpoints, apart from `/api/team-requests`. The screen moves from the policies page to the finance page.

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy async, alembic, PostgreSQL, Next.js, next-intl, node:test.

**Spec:** `docs/superpowers/specs/2026-12-28-many-people-admin-design.md`

## Global Constraints

- The gateway's code does not change. `/api/team-requests` and `/api/external` keep their form.
- Nothing is copied to people: what applies is looked up. Order for a model: own, groups as listed, default.
- "Used up" is spent >= budget, "near" is spent >= 80% of it and includes the used up ones. A budget of 0 is in neither.
- Only spend of personal keys counts (`team_id = ''`). LiteLLM's old personal budget is shown as **기존 예산**.
- Lists answer within 1 second with 100,000 people. LiteLLM's database gets one light question per list.
- No list of people becomes one SQL parameter each: PostgreSQL takes 32,767 at most. Lists go as arrays or in parts.
- API errors in English. Screen words: TPM before RPM, **무제한**, 최고 관리자, 개인, 그룹, never "속도 한도". What is not limited is not shown.
- Money is in dollars in the API and in nano-dollars in the tables.

## Review Focus

- A person in two groups, in a group without a value, with an own "no limit", with a budget of 0 for one model or for all.
- The moment a period ends: a raise, a request and the lists all have to agree on it, for hours as well as months.
- Two admins who approve the same request, a person who sends twice, a request whose person lost access or whose default went up meanwhile.
- A person who is in LiteLLM but never signed in to the portal, one the portal knows under another id, a name with `%` or `_` in the search.
- Going back from the detail screen, or opening a link with filters: the filters are still there, and a page that is gone shows the last one.

---

### Task 1: The fullest budget of each person

**Files:** Create `backend/app/services/people_budgets.py`, `backend/tests/test_people_budgets.py`. Modify `backend/app/api/subject_limits.py`, `backend/app/services/own_limits.py` (`_people`, `_subjects` become public).

**Interfaces, produces:**
- `people_budgets.NEAR = 0.8`.
- `async crowded(db, litellm_db, at=None) -> list[Crowded]`, `Crowded(user_id, share, models)`: everybody with personal access over `NEAR`, fullest first, then by id.
- `async people_rows(db, litellm_db, user_ids, at=None) -> dict[str, dict]`: `user_id, name, access, spent, budget, period, window, share, model, source ("own" | "group" | "default" | "litellm" | None), group, tpm, rpm, own_models, own_total, total {spent, budget, period, window, source, group}`.
- `async list_people(db, litellm_db, *, state, group, search, page, page_size) -> {total, items}`, `async count_people(db, litellm_db) -> {near, used_up, own}`.
- `GET /api/admin/limits/people?state=near|used_up|own&group=&search=&page=&page_size=`, `GET /api/admin/limits/people/summary`.

- [ ] Tests: own, group, default, two groups in both orders, own "no limit", 0 for a model and for all, a model's budget fuller than the total, LiteLLM's old budget fuller than the new one, with its date over, with a date to come.
- [ ] Tests: `1mo`, `7d`, `10d`, `6h` side by side. Spend of team keys does not count. Without personal access only in `own`.
- [ ] Test: `crowded` agrees with `people_rows` for 300 made up people with a fixed seed, for every share.
- [ ] Tests, list: states, group, search by id, name, e-mail and with `%`; pages; 40,000 ids at once do not break it. Only a super user.
- [ ] See them fail, implement, see them pass, commit.

### Task 2: More for this period only

**Files:** Create `backend/app/db/models/custom_personal_budget.py` (both tables), `backend/migrations/versions/082_personal_budgets.py`, `backend/app/services/personal_raises.py`, `backend/tests/test_personal_raises.py`. Modify `models/__init__.py`, `tests/conftest.py`, `services/subject_limits.py` (`_table`, `save_rows`), `services/people_budgets.py`, `api/model_rate_limits.py` (`_budgets_now`, `rules_for_gateway`), `api/external.py`, `api/model_budgets.py`, `api/subject_limits.py`.

**Interfaces, produces:**
- `CustomPersonalBudgetRaise(user_id, model, nanos, ends_at, updated_by, updated_at)`, key `(user_id, model)`.
- `async raises_of(db, user_ids=None, at=None) -> dict[tuple[str, str], Raise]`, `Raise(nanos, ends_at)`: those that last now.
- `async set_raises(db, litellm_db, user_id, amounts: dict[str, Decimal], by)`: over what applies, until its period ends. The caller commits. 409 without a budget to raise, 422 when it is not more.
- `async drop_raises(db, user_id, models=None)`.
- `PUT /api/admin/limits/users/{id}/raise {"rows": [{"model", "budget"}]}`, `DELETE ...?model=`. Both answer with the person's table. Its rows get `raise: {budget, until} | None`.
- Rows of `/api/me/model-budgets` get `raised_until`, and `budget` is the raised one.

- [ ] Tests: the rules for the gateway hold the raised amount as the person's own with the cycle of what applies, for default, group and own; a higher or lifted default wins; after `ends_at` it is as before; no question to LiteLLM's database without raises.
- [ ] Tests: saving a budget for good for a model ends its raise, saving TPM and RPM does not; `reset` ends it.
- [ ] Tests: people's list and the person's own page show the raised amount and until when.
- [ ] Migration up and down on an empty database, equal to the models.
- [ ] See them fail, implement, see them pass, commit.

### Task 3: Requests for a larger personal budget

**Files:** Create `backend/app/services/personal_budget_requests.py`, `backend/app/api/personal_budget_requests.py`, `backend/tests/test_personal_budget_requests.py`. Modify `app/main.py`, `api/portal_settings.py`.

**Interfaces, produces:**
- `CustomPersonalBudgetRequest(id, user_id, nanos, once, message, ends_at, status, approved_nanos, approved_once, reviewed_by, comment, created_at, reviewed_at)`; one row with status `pending` per person, held by a partial unique index.
- Settings `personal_budget_requests_enabled` (true when never set) and `personal_budget_request_max` (null is no limit) in `GET` and `PUT /api/settings`.
- `/api/personal-budget-requests`: `POST {budget, once, message}` 201, `GET /mine -> {enabled, max_budget, requests}`, `DELETE /{id}`; for a super user `GET ?status=&search=&page=&page_size= -> {total, waiting, items}`, `GET /{id}/history`, `POST /{id}/approve {budget?, once?, comment?}`, `POST /{id}/reject {comment?}`.
- An item has `now` (the total of `people_rows`) and `blocked_by` (`{model}` or `{old: true}`) when another budget is used up first.

- [ ] Tests: ask, see, cancel; twice at once; off; over the most; not more than now; without a budget; empty reason; a stranger's request is neither seen nor cancelled nor approved.
- [ ] Tests: approve as asked and with another amount and time; once becomes a raise, for good becomes an own value and leaves a larger raise; two at once; over; lost access; default went up; nothing half saved when LiteLLM does not answer.
- [ ] Test: `/api/team-requests` answers the same with and without personal requests.
- [ ] See them fail, implement, see them pass, commit.

### Task 4: Out of a group, and the lists of own values

**Files:** Modify `backend/app/api/access_groups.py`, `backend/app/services/own_limits.py`, `backend/tests/test_access_groups_api.py`, `backend/tests/test_subject_limits_api.py`.

- `POST .../users/remove`: `keeps_access` for each `removed` person.
- `GET /api/admin/limits/own`: `budget, period, own_budget, tpm, rpm, own_rate` over all models.

- [ ] Tests, see them fail, implement, see them pass, commit.

### Task 5: The screen for budgets and limits

**Files:** Modify `frontend/src/app/(app)/admin/finance/page.tsx`, `components/allocation-policies.tsx`, `components/default-limits.tsx`, `hooks/use-subject-limits.ts`, `lib/legacy-routes` or where old addresses are kept, `messages/ko.json`, `messages/en.json`. Create `components/people-limits.tsx`, `lib/people-limits.ts`, `tests/people-limits.test.mjs`.

- [ ] Tabs `limits`, `usage`, `budget` of the finance page, `limits` first. `/admin/policies?tab=limits` leads there and keeps the rest of the address.
- [ ] Counts, defaults, groups, people with filters in the address. Lists of teams, members and keys with their values.
- [ ] Tests for the words of a row and for the address. Build, lint, look at it with 30,000 people, commit.

### Task 6: Changing one person

**Files:** Create `components/person-limits-dialog.tsx`. Modify `components/subject-limits.tsx`, `lib/subject-limits.ts`, `hooks/use-subject-limits.ts`.

- [ ] **계속** is the table there is. **이번 주기만** has the rows with a budget and only amounts. Both on the person's detail page too. A raise can be cancelled where it is shown.
- [ ] Tests, build, look at it, commit.

### Task 7: Asking and answering

**Files:** Create `components/personal-budget-request.tsx`, `components/personal-budget-requests-admin.tsx`, `hooks/use-personal-budget-requests.ts`. Modify `components/my-limits.tsx`, `app/(app)/requests/page.tsx`, `app/(app)/admin/requests/page.tsx`, `components/default-limits.tsx` (switch, most, waiting count).

- [ ] Tests, build, ask and approve through the screens, commit.

### Task 8: Many people out of a group

**Files:** Modify `components/access-group-users.tsx`, `components/access-group-dialogs.tsx`.

- [ ] Paste, check, take out. Tests, build, look at it, commit.

### Task 9: With 100,000 people, from the request to the gateway

- [ ] Real gateway, backend, PostgreSQL and Redis in throwaway containers: used up, refused, asked, approved, answered within 30 seconds, refused again after the period.
- [ ] Measure every screen with 100,000 people. Narrow screen, English, empty, errors.
- [ ] All suites. Review of the whole branch by a fresh reader, fixes, commit.
