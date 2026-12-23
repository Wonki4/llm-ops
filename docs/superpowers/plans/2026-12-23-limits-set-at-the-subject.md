# Limits and budgets set at the subject: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Set budgets and TPM, RPM where the subject is (a person, a team, its members, a key, the defaults), one table with all its models at a time, and keep the budget over all models the same in LiteLLM.

**Architecture:** One backend service reads and saves "the table of one subject". Thin routes give each subject its own path and permission. A second service holds everything that touches LiteLLM's own values for a subject. The portal rows are written first and committed only after LiteLLM took its part. One frontend component shows and edits any such table; the pages only pass it a path.

**Tech Stack:** FastAPI, SQLAlchemy async, PostgreSQL, Next.js, TanStack Query, next-intl.

**Spec:** `docs/superpowers/specs/2026-12-23-limits-set-at-the-subject-design.md`

## Global Constraints

- Gateway code and tables do not change. No migration.
- Only `team_user` rules can be saved by a team admin, and only of the team in the path. A rule for one member needs an actual member.
- A budget over all models is saved in LiteLLM for team, each member, one member and key. Not for a person, not for the defaults.
- LiteLLM budgets are saved with `budget_duration` `1mo`.
- "No limit" for one member is saved in LiteLLM as 10^9 dollars, 10^12 TPM or RPM when the team has a common value. Every screen shows that as no limit.
- Other routes that change a LiteLLM budget change the new one only where a new total budget already applies.
- Names: 개인, 팀, 팀원, 키, with "마다" for defaults. "한도", "TPM, RPM", TPM before RPM. Never "속도 한도".
- `messages/ko.json` and `messages/en.json` have the same keys. Do not touch `model_demand.py`, `model-demand.tsx`, `model_deployments.py`, `capacity_*.py`, `deployment_capacity.py`, `deployment-capacity.tsx`.
- Nothing is pushed.

## Review Focus

- A team admin of team A saving for team B, for the team itself, or for someone who is not a member: refused, nothing written.
- LiteLLM refuses or is down: nothing changes in the portal, and the person is told.
- "Back to the default" on a member's total: the member follows the team's common budget and TPM, RPM again in LiteLLM too.
- A raise for a time while the member has a new total budget: works at once, ends by itself, the set value is untouched.
- A team with LiteLLM budgets and no new ones: every screen and route works as before.

---

### Task 1: LiteLLM's own values of a subject

**Files:** Create `backend/app/services/litellm_totals.py`, `backend/tests/test_litellm_totals.py`. Modify `backend/app/clients/litellm.py` (`patch_team_member(team_id, user_id, **fields)`, sends null as null), `backend/app/api/admin_users.py` (its user row writing moves here), `backend/tests/conftest.py` (LiteLLM tables with the columns used).

**Produces:**
```python
NO_BUDGET = 10**9; NO_RATE = 10**12
def limit_or_none(value, none) -> number | None        # values at or above ``none`` are no limit
@dataclass(frozen=True) class Totals: name, models: list[str], budget, spent, tpm, rpm, own: bool, model_tpm: dict, model_rpm: dict, owner, team_id
async def totals_of(litellm_db, subject: Subject) -> Totals | None      # None: LiteLLM has no such subject
def keeps_budget(subject: Subject) -> bool
UNCHANGED = ...
async def write_totals(litellm, litellm_db, subject, now: Totals, *, budget=UNCHANGED, rate=UNCHANGED, reset=False, email=None) -> None
async def write_user_row(litellm, litellm_db, user_id, email, fields: dict) -> None
```

- [ ] Tests first, with real rows and a mocked client, one per line:
  - team budget 500: `update_team("team-x", max_budget=500.0, budget_duration="1mo")`; cleared: `update_team("team-x", max_budget=None)`
  - common 50 and rate (1000, 10): `team_member_budget=50.0, team_member_budget_duration="1mo", team_member_tpm_limit=1000, team_member_rpm_limit=10`
  - one member 80: `max_budget_in_team=80.0, budget_duration="1mo"`; no limit with a common 50: `max_budget_in_team=10**9`; only the rate, without an own row: also `max_budget_in_team=None`, so that the budget goes on following
  - reset of a member: all four null, then `LiteLLM_TeamMembership.budget_id` is the team's common one
  - key 5 and reset of a key: `update_key(KEY, max_budget=5.0, budget_duration="1mo")`, then all null
  - person: rate null is written with SQL, budget is never sent
  - `totals_of` for each kind; a member with an own row, on the shared row and without a row; 10^9 reads as None; an unknown team is None
- [ ] Run: fail. Implement. Run: pass. `test_admin_users*` stay green. Commit.

### Task 2: The table of one subject

**Files:** Create `backend/app/services/subject_limits.py`, `backend/tests/test_subject_limits.py`.

**Consumes:** Task 1. **Produces:**
```python
class Change(BaseModel): model; budget: Decimal|None; tpm: int|None; rpm: int|None; reset: bool = False   # what is not sent stays
async def read_table(db, litellm_db, litellm, subject, *, editable: bool) -> dict | None
async def save_rows(db, litellm_db, litellm, subject, rows: list[Change], by: str, email=None) -> None
async def follow_litellm(db, subject, dollars: float|None, by: str) -> bool
```
Table: `scope, team_id, user_id, key_hash, name, month, starts_again, editable, total_rate, boost, rows[]`.
Row: `model, spent, budget, own_budget, other_budget, tpm, rpm, own_rate, other_tpm, other_rpm, priced, litellm`. `other_*` applies without the own value. `litellm` is `{budget, spent, differs}` on the total and `{tpm, rpm}` on a model.

- [ ] Tests first:
  - rows are the total, then the models the subject can use by name, then models that still have a value or spend; groups and "all models" are expanded; a team without models can use all
  - a member's row says own, common or default, and what applies without the own value
  - the total budget: the rule if one applies, else LiteLLM's; `differs` when the amounts differ or LiteLLM's is used up
  - only sent rows change; `reset` deletes both rules; empty with nothing behind it is no rule; empty over a common value is an own "no limit"
  - rates on the total go to LiteLLM, and are refused for defaults; two rows for one model are refused
  - LiteLLM refuses: `HTTPException` 502 and no rule changed
  - a member whose budget is raised for a time: saving the total budget or resetting the total is 409, other rows are saved
  - `follow_litellm` writes only where a total budget applies
- [ ] Run: fail. Implement. Run: pass. Commit.

### Task 3: Routes and permissions

**Files:** Create `backend/app/api/subject_limits.py`, `backend/tests/test_subject_limits_api.py`. Modify `backend/app/main.py`, `backend/app/api/model_rate_limits.py`, `model_budgets.py` and their tests (admin routes and what only they used go away; `/api/me/…` and the gateway's stay).

**Produces:** the eight paths of the spec's API table. `PUT` body `{"rows": Change[]}` (1 to 1000), answer is the new table. Lists: `?page=&page_size=&search=` with `{total, items}`; member item `user_id, name, spent, budget, tpm, rpm, models, boost`; own item `scope, team_id, team_alias, user_id, key_hash, key_alias, key_owner, models`.

- [ ] Tests first: a matrix of (super user, admin of the team, admin of another team, member, stranger) by path and method; the member path refuses someone outside the team with 404; the list has members with a rule or an own LiteLLM row and only actual members; defaults of each scope; search and pages.
- [ ] Run: fail. Implement. Run: pass. Remove the old admin routes. Whole backend suite against the known baseline. Commit.

### Task 4: Keeping the total in step

**Files:** Modify `backend/app/services/model_budgets.py` (`raised(db, budgets) -> list[Budget]`), `api/model_rate_limits.py` (`rules_for_gateway`), `api/model_budgets.py` (`_with_spend`), `api/teams.py` (member budget; `default_member_*` leave `PUT settings`; 10^9 and 10^12 read as none), `api/team_requests.py`, `api/external.py`. Test `backend/tests/test_total_budget_follows.py`.

- [ ] Tests first: each of member budget, approval without a period, external team budget by id and by name changes the new total where one applies and leaves the table empty otherwise; a raise for a time shows in the gateway's rules and `/api/me/model-budgets`, only while active and only when higher; the set value is untouched.
- [ ] Run: fail. Implement. Run: pass. Commit.

### Task 5: The shared table

**Files:** Create `frontend/src/lib/subject-limits.ts`, `frontend/src/hooks/use-subject-limits.ts`, `frontend/src/components/subject-limits.tsx`, `frontend/tests/subject-limits.test.mjs`. Modify `frontend/messages/*.json` (namespace `subjectLimits`).

**Produces:**
```ts
useLimitsTable(path), useSaveLimits(path)
draftOf(rows), changesOf(rows, draft), badCells(draft), blockedUntilReset(row, budgetText)
<SubjectLimits path title hint readOnlyNote? bare? />
```

- [ ] Tests first for the four functions: only changed rows; budget and rate apart; both rates together; "back to the default" sends `reset`; a bad number names its cell; the notice when LiteLLM's spend is at or above the amount.
- [ ] Run: fail. Implement. Run: pass; tsc, eslint. Commit.

### Task 6: 팀 설정

**Files:** Create `frontend/src/components/team-limits.tsx`. Modify `team-detail.tsx`, `admin/teams/[teamId]/page.tsx`, `hooks/use-api.ts`, `types/index.ts`, messages.

- [ ] Three cards: the team, each member, members with values of their own (list, search, pages, "팀원 추가" among the team's members, a member's table opens in place). The card 멤버 기본 예산 and the LiteLLM line on the admin page go away.
- [ ] tsc, eslint, node tests; look at it as super user, team admin at 1240 and 375 px. Commit.

### Task 7: 사용자 상세

**Files:** Modify `admin/users/[userId]/page.tsx`, `personal-access-card.tsx`, messages.

- [ ] 개인: model access and the person's table; LiteLLM's personal budget only for those who have one. 팀: values of this person per team, read only, with a link to the team's settings. 키: the key's table in the edit dialog; LiteLLM's limits per model only where a key has some of its own. The two cards at the bottom and "한도 무제한" go away.
- [ ] Checks as in Task 6. Commit.

### Task 8: 기본 할당 정책, and what goes away

**Files:** Create `frontend/src/components/default-limits.tsx`. Modify `allocation-policies.tsx`, `admin/models/detail/[...modelName]/page.tsx`, `budgets-management.tsx`, `lib/model-budgets.ts` (`oldBudget` takes LiteLLM's spend: the same amount is shown once unless LiteLLM's is used up), `my-limits.tsx`, `personal-detail.tsx`. Delete `model-rate-limits.tsx`, `subject-fields.tsx`, the admin parts of `model-budgets.tsx`, hooks and libs only they used, their messages.

- [ ] Tests first for `oldBudget`. Then the tab "예산·한도": choose a kind, its default table, the subjects with values of their own with links.
- [ ] No unused message keys in the two old namespaces. Checks as in Task 6. Commit.

### Task 9: Documents

- [ ] `docs/gateway-model-limits.md`: where each is set and by whom, the total in LiteLLM, time zone, raises. The two specs of 2026-12-22 point to the new one where their screens and permissions are replaced. Commit.

### Task 10: Whole check

- [ ] Backend, gateway and frontend suites, `next build` in a copy, one run against a real LiteLLM 1.102.0 for the writes of Task 1 when memory allows, all screens in the preview in Korean and English at 1240 and 375 px as super user, team admin and member. Then one review of the whole range by a fresh reviewer.
