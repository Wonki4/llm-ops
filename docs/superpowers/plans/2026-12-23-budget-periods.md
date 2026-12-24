# Budget Periods Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Every budget has its own period: a day, a week, a month, N hours or N days.

**Architecture:** One backend module works out windows (period, start, end). The ledger gets a table per day and one per hour beside the monthly one. The gateway receives the current and next windows with the rules and keeps a Redis total per window. LiteLLM gets the period of a budget over all models.

**Tech Stack:** FastAPI, SQLAlchemy, Alembic, PostgreSQL, Redis Lua, Next.js, next-intl.

**Spec:** `docs/superpowers/specs/2026-12-23-budget-periods-design.md`

## Global Constraints

- Periods: `1d`, `7d`, `1mo`, `2d`..`90d` without `7d` and `30d`, `1h` `2h` `3h` `4h` `6h` `8h` `12h`.
- Windows follow `schedule_timezone`. Weeks start on Monday, hours at midnight.
- Existing budgets are `1mo`. Nothing of this branch is released, so the wire format between gateway and backend may change.
- 100,000 people: what they spend in a minute is written well within a minute. A call still looks at six totals at most.
- Daily rows stay 100 days, hourly rows 2 days.
- ko and en messages keep equal keys. No "속도 한도".

## Review Focus

- A cost that arrives late or after a window turned counts in the window it ended in.
- Changing only the amount of an N-day budget does not start it again, here or in LiteLLM.
- A member who gets an own value or a raise under an N-day common budget keeps the common start.
- A shorter period does not leave anyone blocked in LiteLLM by what they spent before.
- Rows of one table with different periods show and compare their own spend.

---

### Task 1: Windows and the ledger (backend)

**Files:** create `backend/app/services/budget_periods.py`, `backend/migrations/versions/078_budget_periods.py`, `backend/tests/test_budget_periods.py`; modify `custom_model_budget.py`, `custom_model_spend.py`, `services/model_budgets.py`, `jobs/compare_spend.py`, `jobs/reset_team_membership_budget.py`, `api/external.py`.

**Interfaces, produces:**
- `MONTH = "1mo"`, `is_period(text) -> bool`, `known_period(duration: str | None) -> str | None` (LiteLLM's word for one of ours)
- `Window(period, start, end)` with `.id`; `window(period, since, now) -> Window`; `windows(period, since, now, count=3)`; `parse(id) -> Window` (ValueError)
- `CustomModelBudget.period: str`, `.since: date | None` (N days only)
- `SpendRow.at: int` instead of `month`; `spend_of(db, window, subjects)`; `spent_in(db, {(subject, window)}) -> dict[(subject, window), dict[model, nanos]]`
- `POST /spend-totals` takes `window` instead of `month`

Tests: every period at its boundary in Seoul; N days from `since`; ids read back; a batch lands in all three tables once; free models add no daily rows; old rows go away; sums per window kind and scope.

### Task 2: The gateway counts per window

**Files:** modify `gateway/app/limit_rules.py`, `spend.py`, `rate_limit.py`, `metering.py`, `backend/app/api/model_rate_limits.py` and the tests of each.

**Interfaces, produces:** `/rate-limits` sends `budgets[].cycle` and `windows: {cycle: [[id, ends_at, starts_again], ...]}`; `Budget(scope, subject, model, nanos, who, window, ends_at, starts_again)`; `charge(key_hash, owner, cost, now)`.

Tests: the same key under a daily and a monthly budget; a turned window; the refusal text per period; the ledger row carries the quarter hour; a total ends shortly after its window.

### Task 3: Saving, reading and LiteLLM

**Files:** modify `services/subject_limits.py`, `litellm_totals.py`, `own_limits.py`, `member_budget_boost.py`, `api/model_budgets.py`, `api/teams.py`, `api/external.py`.

**Interfaces, produces:** `Change.period`; rows carry `period`, `other_period`, `window {period, start, end}`; `litellm.period`; `write_totals(..., budget, period, since)`; `restart_in_litellm(litellm_db, subject, at)`.

Tests: amount only keeps `since`; same period as the applied one inherits it; a shorter period restarts LiteLLM's count, a longer one does not; a member's N-day row ends with ours; raise and its end keep the period; the external API and other screens keep or change it.

### Task 4: Screens

**Files:** modify `frontend/src/lib/subject-limits.ts`, `lib/model-budgets.ts`, create `lib/budget-periods.ts`, modify `components/subject-limits.tsx`, `my-limits.tsx`, `team-detail.tsx`, `messages/*.json`, tests.

Tests (node): period words and labels, bad custom values with their reason, changes send amount and period together, unchanged rows send nothing.

### Task 5: Checks

Real LiteLLM 1.102.0 with gateway and backend; 100,000 people writing and calling; every screen in ko and en at 1240 and 375 px; full suites; one fresh review of the branch part; guide and design docs.
