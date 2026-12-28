# A Model Outside the Total of All Models Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A super admin takes a model out of the total over all models (budget, TPM, RPM) of people's personal keys, for one person, an access group or everyone.

**Architecture:** The mark is a column of the budget row and applies with it. The backend picks the budget as before, with marked groups first, and tells the gateway. The gateway holds people with such models against a second total in Redis whose name says what it leaves out, `*["glm-vision"]`, and goes on charging the plain `*`. The money of an answer goes to the model that LiteLLM says answered. A separate switch empties the TPM and RPM that LiteLLM keeps for each personal key.

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy async, alembic, PostgreSQL, Redis Lua, Next.js, next-intl, node:test.

**Spec:** `docs/superpowers/specs/2026-12-28-outside-the-total-design.md`

## Global Constraints

- Only personal keys: scope `user` (one person, everyone) and `group`. 422 for team, member, key and the row of all models.
- The mark and the amount never come from two places. "Unlimited outside" exists only where somebody saved it.
- A marked row stores budget, TPM and RPM, also "no limit".
- A total set for one key counts every model. The default total of keys leaves the models out on personal keys.
- What the gateway holds against, every screen and every list show the same amount.
- `/api/team-requests`, the request and approval endpoints and `/api/external` keep their form. New fields are only added.
- A backend from before answers 0 for a total it does not know. That 0 never gets into Redis.
- Messages without a model left out stay as they are. API errors in English. Screen words: **합계에서 빼기**, **합계에서 뺌**, **제외**, TPM before RPM, **무제한**, 최고 관리자.
- Lists with 100,000 people and 40 marked groups take at most twice as long as today.
- Python 3.11 at most. Names chosen by clients never become names in Redis.

## Review Focus

- A person in a marked and an unmarked group, with an own amount, with a raise, whose group is deleted: gateway, table, list and own page agree.
- A request that names several models, by alias, deployment id or model string, or that LiteLLM hands on by its own settings: money spent inside the total is always counted there.
- Switching the mark on and off in the middle of a period, and while calls are under way.
- Old and new backends and gateways side by side, in both orders of the rollout.
- Emptying and undoing twice, or stopping half way, and keys that were empty on purpose.

---

### Task 1: The model that answered pays

**Files:** Modify `gateway/app/cost.py`, `gateway/app/metering.py`, `gateway/app/proxy.py`. Test `gateway/tests/test_cost.py`, `test_spend.py` or `test_proxy_budgets.py`.

**Interfaces, produces:**
- `cost.Answerer(NamedTuple)`: `deployment: str = ""`, `group: str = ""`; the headers `x-litellm-model-id` and `x-litellm-model-group`.
- `cost_of(rules, path, names, by: Answerer, tokens, outside: Container[str] = ()) -> Cost`. Order: the group, if LiteLLM names one; the deployment as before; otherwise the first named model that is not in `outside`, or the first one.
- `Meter.settle(content=None, headers=None)`.

- [ ] Tests, `cost_of`: a Messages answer after a `fallbacks` of the request and after one of LiteLLM's settings, chat after LiteLLM's settings, an alias, a deployment id and a model string as group, a group that only LiteLLM knows after a fallback, no header with a marked first model. The price is that of the deployment only when it belongs to who answered, else the dearest of that model.
- [ ] Test through the proxy, stream or not: the row for the portal and the totals in Redis name the model that answered.
- [ ] See them fail, implement, whole gateway suite green, commit.

### Task 2: The mark in the backend

**Files:** Create `backend/migrations/versions/083_outside_total.py` (column `outside_total boolean not null default false`; table `custom_personal_key_rate(key_hash pk, tpm, rpm, at)`). Modify `db/models/custom_model_budget.py`, `services/group_values.py`, `services/model_budgets.py`, `services/subject_limits.py`, `services/model_rate_limits.py`, `services/people_budgets.py`, `api/model_budgets.py`, `api/model_rate_limits.py`, `api/external.py`. Tests beside each.

**Interfaces, produces:**
- `model_budgets.total_but(models) -> str` (`*` or `*["a","b"]`, sorted), `left_out(name) -> frozenset[str] | None` (None for a single model), `in_total(spent: Mapping[str, int], without=()) -> int`.
- `group_values.by_size` puts marked budgets first; `largest(rules, out=())` takes rates only from the groups in `out` when one of those has any; `subject_limits.rules_of` and `model_rate_limits.pick(rules, caller, out=())` use it.
- `Change.outside_total: bool | None`, not sent = what is shown. Rows of a table: `outside_total`, `other_outside_total`; the row of all models: `without: list[str]`; a table of a personal key also `left_out: list[str]`.
- `/api/external/rate-limits`: every budget has `outside_total`. `/api/external/spend-totals`: names as `total_but` makes them, and `"knows_left_out": true` in the answer.
- `/api/me/model-budgets` and `/api/me/model-rate-limits`: `without` on the row of all models.

- [ ] Tests, picking: marked before unmarked whatever the size; of two marked ones the larger; TPM and RPM only from marked groups; own before group before default, each with and without the mark; a raise beside a marked group while LiteLLM's database is away.
- [ ] Tests, saving: on with grey values stores all three; blank ones as "no limit" with nothing behind; off keeps what is shown and drops "no limit" with nothing behind; off for one person whose group has the mark; only the amount changed keeps the mark; reset removes both; 422 for the other scopes and for the total; sent without the field by an older screen.
- [ ] Tests, sums: table, list, counts, own page, a personal key under the default total and with its own, a team key, `spend-totals`.
- [ ] Test: `crowded` agrees with `people_rows` for 300 made up people with marks. `git grep "sum(.*spen"` shows no sum over all models that does not go through `in_total`.
- [ ] See them fail, implement, whole backend suite with the known failures only, commit.

### Task 3: The gateway leaves it out

**Files:** Modify `gateway/app/limit_rules.py`, `rate_limit.py`, `spend.py`, `metering.py`. Tests `test_limit_rules.py`, `test_rate_limit.py`, `test_spend.py`, `test_proxy_budgets.py`, `test_proxy_limits.py`, `limit_state.py`.

**Interfaces, produces:**
- `limit_rules.Amount(nanos, cycle, outside)` in `Rules.budgets`; `Rules.left_out(owner) -> tuple[str, ...]`, sorted, empty for team keys.
- `Limit.without`, `Budget.without: tuple[str, ...] = ()`. `Budget.model` stays `*`, `holds.field_of` does not change.
- `rate_limit.total_of(budget)` has the left out models in its name.

- [ ] Tests, rules: TPM and RPM only from marked groups; the total is not among the limits and budgets of a call that means only models left out, and is for any other; the key's default total and its own; an old backend that sends no mark.
- [ ] Tests, holds: a call to a marked and another model holds only the other one's money in the total.
- [ ] Tests, spend: a cost inside goes to `*` and to the reduced total, one outside only to `*`; `*` is not made when it is missing; on, off and on again; an answer without the sign starts and raises nothing and is asked again; `catch_up` reads the name back.
- [ ] Tests, messages: one, three and five models left out, for budget, TPM and RPM, used up and in use.
- [ ] See them fail, implement, whole gateway suite green, commit. Then real calls with the trial stack.

### Task 4: The screens

**Files:** Modify `frontend/src/lib/subject-limits.ts`, `lib/model-budgets.ts`, `lib/people-limits.ts`, `components/subject-limits.tsx`, `components/my-limits.tsx`, `messages/ko.json`, `messages/en.json`. Tests `frontend/tests/*.test.mjs`.

**Interfaces, produces:** `RowDraft.outside: boolean`, `LimitChange.outside_total?: boolean`, `canTakeOut(table, row)`, `LeftOut({models})`.

- [ ] Tests, lib: the draft starts with the shown mark; only a change is sent; reset shows the other mark; what is typed and the mark together.
- [ ] Implement. `tsc`, eslint, node tests, build. Look at it with example data: group, default, person (from group, own), key, own page, phone width, dark. Commit.

### Task 5: TPM and RPM of personal keys counted by the gateway alone

**Files:** Create `backend/app/services/personal_key_rates.py`, `backend/app/db/models/custom_personal_key_rate.py`, `backend/tests/test_personal_key_rates.py`, `frontend/src/components/personal-key-rates.tsx`. Modify `services/portal_keys.py`, `services/subject_limits.py`, `services/litellm_totals.py` or its callers, `api/admin_users.py`, `api/subject_limits.py`, `api/portal_settings.py`, `components/default-limits.tsx`, `components/subject-limits.tsx`, messages.

**Interfaces, produces:**
- Setting `personal_rates_only_gateway`; `is_only_gateway(db) -> bool`.
- `GET /api/admin/limits/personal-keys?page=` `{only_gateway, tpm, rpm, same, other, items: [{user_id, name, key_alias, tpm, rpm}], default: {tpm, rpm}}`; `PUT` and `DELETE` of the same path do and undo it and answer with the same.
- `issue_portal_key` sends no TPM and RPM for a personal key then, and writes down what it would have sent.

- [ ] Tests: 409 without both default totals, and for blanking them afterwards; only equal personal keys are emptied, in parts; other values, keys empty on purpose, keys with an own total and team keys stay; people's equal totals; a new key; undo fills what is still empty and only that; both twice, and after a stop half way.
- [ ] See them fail, implement, backend suite, screens, commit. Then with the real LiteLLM of the trial.

### Task 6: Guide and the whole check

**Files:** Modify `docs/gateway-model-limits.md`.

- [ ] The guide: what it means, how to switch it on, LiteLLM's own handing on, the button, the order of the rollout.
- [ ] Every check under "확인하는 방법" of the spec, with numbers.
- [ ] Whole suites, one fresh review of the branch, one fix pass, commit.
