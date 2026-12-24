# Budgets per Access Group and Access for Everyone Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Everyone gets the same models, budget and TPM/RPM by default, some access groups get more, and TPM/RPM over all models are held by the gateway as well as by LiteLLM.

**Architecture:** A group's values are rules of a new scope `group` in the two tables that exist. Nothing is copied to people: the gateway learns with a key's owner which groups the person is in, and takes the first rule of own, groups in order, default. Rates over all models become rules with the model `*`, as total budgets already are. Grants of many people are written by SQL in the table LiteLLM reads.

**Tech Stack:** FastAPI, SQLAlchemy async, PostgreSQL 16, Redis (single or cluster), Next.js 16, React Query, next-intl.

**Spec:** `docs/superpowers/specs/2026-12-24-group-budgets-and-default-access-design.md`

## Global Constraints

- Order per model row: the person's own value, the groups in the order of the list, the default. It replaces, it does not add. Budget and TPM/RPM are picked apart.
- A group's value is per person and only for personal keys. Counter names stay, so what was spent goes on.
- A person's total budget is only in the gateway. Total TPM/RPM of a team, each member, member, key and person are in both; defaults and groups only in the gateway.
- No migration. `scope = 'group'`, the group's name in `team_id`. Order and default group are in `custom_portal_settings`.
- An older gateway with this backend, and this gateway with an older backend, work as today.
- The API for budget raises and their approval does not change.
- Chunks of 5,000 people, pages of 50. A request asks the backend nothing more than today. 100,000 people at once.
- API messages are in English. On screen: TPM before RPM, 무제한 where a word is needed, nothing where nothing is limited, 개인, 팀, 팀원, 키, 그룹.
- `messages/ko.json` and `en.json` have the same keys and are edited textually. No file of the deployment-throughput branch is touched (`model_demand.py`, `model_deployments.py`, `capacity_*.py`, `deployment-capacity.tsx`, `model-demand.tsx`).

## Review Focus

- Someone was never given access but has a key without a team, made outside the portal. LiteLLM reads an empty list as every model, so a grant would take models away. They are skipped, at the first login too. (Task 6)
- A group and a team have the same name. The group's rule must not reach the team's keys, in the backend or the gateway. (Tasks 1, 2)
- A name may mean several models (`litellm_params.model` shared by two). The call counts once for `*`, not once per model. (Task 3)
- The last model of a group is deleted in LiteLLM, and the group with it. Its values are still shown and can be deleted, and do not come back with a new group of that name. (Task 5)
- The order is saved from a screen that is out of date: names that are gone are dropped, groups it did not list keep a place. (Task 5)

## Files

| File | Job |
|---|---|
| `backend/app/services/access_group_settings.py` (new) | order, default group, which groups have values, forgetting a group |
| `backend/app/services/group_members.py` (new) | grants of many people by SQL: add, remove, a page, everyone |
| `backend/app/api/default_access_group.py` (new) | choose the group for everyone, count, give |
| `backend/app/services/model_rate_limits.py`, `subject_limits.py`, `litellm_totals.py` | which value applies, tables, saving in both |
| `gateway/app/limit_rules.py`, `metering.py`, `spend.py` | groups of an owner, limits over all models |
| `frontend/src/components/access-group-list.tsx`, `access-group-users.tsx`, `default-group-card.tsx` (new) | order, a group's people, the card for everyone |

Backend tests run with the fixture `db` on a throwaway Postgres (`RATE_LIMIT_TEST_DATABASE_URL`, and `APP_DATABASE_URL`, `APP_LITELLM_DATABASE_URL` set to it): `cd backend && python -m pytest -q tests/<file>`. Gateway tests run on a single Redis and on a cluster. Frontend: `cd frontend && node --test tests/*.test.mjs && npx tsc --noEmit && npx eslint src`.

---

### Task 1: Which value applies

**Files:** create `backend/app/services/access_group_settings.py`, `backend/tests/test_access_group_settings.py`; modify `services/model_rate_limits.py`, `services/subject_limits.py`, `api/model_rate_limits.py`, `api/model_budgets.py`, `tests/conftest.py` (temp `custom_portal_settings(key varchar(128) PRIMARY KEY, value text, updated_at timestamptz DEFAULT now(), updated_by text)`; `metadata jsonb` and a primary key for `LiteLLM_UserTable`), `tests/test_total_budget_follows.py` (it creates that table itself).

**Produces:**
```python
# access_group_settings.py
class GroupOrder(NamedTuple):
    listed: tuple[str, ...]; default: str | None
    def sort(self, names: Iterable[str]) -> list[str]   # listed, the others by name, the default last
async def group_order(db) -> GroupOrder
async def save_order(db, names: Iterable[str], by: str) -> None          # caller commits, as below
async def save_default(db, group: str | None, by: str) -> None
async def groups_with_values(db) -> set[str]
async def forget_group(db, group: str) -> None                           # its rules in both tables and its place
# model_rate_limits.py
class Caller: user_id; team_id; key_hash; groups: tuple[str, ...] = ()   # groups in order, personal keys only
def source_of(rule) -> str                                               # + "group"
async def groups_of(db, litellm_db, user_ids: Iterable[str]) -> dict[str, tuple[str, ...]]
# subject_limits.py: rows of a table
"budget_from": str | None, "rate_from": str | None                       # the group a value comes from
```

- [ ] Tests first, the example of the spec for `glm-5` (default $10, `developers` $50, HONG $200): nobody's group gives 10, `developers` 50, HONG 200. Then:
```python
assert GroupOrder(("b", "gone"), "everyone").sort({"everyone", "a", "b", "c"}) == ["b", "a", "c", "everyone"]
assert pick(rules, Caller("KIM", "", KEY1, ("researchers", "developers")))["user"].team_id == "researchers"
assert "user" not in pick(rules, Caller("KIM", "developers", KEY1))      # a team with the group's name
```
  - the upper group has no row for the model: the lower one's, then the default
  - a group with only a budget: TPM/RPM come from the next in line
  - `rules_of` for a person: `own` is theirs, `other` the first group's or the default; `rate_from` is null for an own value and for a default
  - `/api/me/model-rate-limits` and `/api/me/model-budgets` of someone in a group: the group's value with `scope: "user"`, `team_id: ""`, `source: "group"`
- [ ] Run, see them fail. Implement: candidates carry their own scope, so `("group", name, "", "")` stands between own and default. `rules_of` takes the groups of all people asked for in one query. Run: pass, with all of `test_model_*`, `test_subject_limits*`, `test_total_budget_follows`. Commit `feat(limits): let a person's group decide between their own value and the default`.

### Task 2: The gateway knows the groups

**Files:** modify `backend/app/services/model_rate_limits.py`, `services/model_budgets.py`, `api/external.py`, `api/model_rate_limits.py`; `gateway/app/limit_rules.py`, `metering.py`, `spend.py`; `gateway/tests/limit_state.py`, `test_limit_rules.py`, `test_proxy_budgets.py`, `backend/tests/test_model_rate_limits_api.py`.

**Consumes:** `group_order`, `groups_with_values`. **Produces:**
```python
# backend
class Owner(NamedTuple): user_id: str; team_id: str; groups: tuple[str, ...] = ()
async def key_owners(litellm_db, key_hashes) -> dict[str, Owner]         # groups: the person's grant without sentinels
# POST key-owners: {"owners": {hash: [user, team, [entries]]}}           GET rate-limits: + "groups": [names with values, in order]
# gateway
class Owner(NamedTuple): user: str; team: str; groups: tuple[str, ...] = ()
Rules.groups: dict[str, int]                                             # place in the order
_PERSONAL_OWNER_TTL = 60                                                 # _OWNER_TTL stays 600 for team keys
```

- [ ] Tests first. Backend: one query for 1,000 keys, entries only for keys without a team, `[]` for `all-proxy-models` and `no-default-models`; `groups` lists only groups with a limit or a budget. Gateway:
  - the same example as in Task 1 for a budget and for a limit, with the order changed between two reads of the rules
  - a team's key gets no group value, also when the group is named like the team
  - two people of one group count apart; one person moved to another group goes on with what was spent
  - after 60 s of a personal key's life its owner is asked again and the call does not wait; a team key after 600 s
  - an answer without groups (older backend) works as today; `found[h][0]`, `found[h][1]` still are user and team
- [ ] Run, see them fail. Implement; `candidates[0]` without its scope stays the subject whose spend is asked for, and group names are interned. Run both gateway suites and the backend tests: pass. Commit `feat(gateway): hold a person to the values of their group`.

### Task 3: The gateway counts TPM and RPM over all models

**Files:** modify `gateway/app/limit_rules.py`, `gateway/app/metering.py`; `gateway/tests/test_limit_rules.py`, `test_proxy_limits.py`, `test_rate_limit.py`.

**Produces:** `rules_for(key, name)` also returns the limits of `ALL_MODELS`, once per call.

- [ ] Tests first:
  - a personal key with 2 RPM over all models: a call to A, one to B, the third to C is a 429 that says `Rate limit reached for all models: 2 requests per minute per user (personal keys). Try again in N seconds.` with `Retry-After`
  - tokens: what A used counts against B, and is corrected when the answer ends
  - a refused call adds to no counter, neither the model's nor `*`
  - a name that means two models, and a client that sends the model `*`, count once
  - a person's `*` counts personal keys only; a team's `*` those of all members
  - six limits and six budgets on one call; a call without any rule asks Redis nothing
- [ ] Run, see them fail. Implement with `dict.fromkeys([*meant, ALL_MODELS])` as `budgets_for` has it. Run both suites: pass. Commit `feat(gateway): count TPM and RPM over all models`.

### Task 4: Total TPM and RPM are saved in both, and a group has a table

**Files:** modify `backend/app/services/subject_limits.py`, `litellm_totals.py`, `own_limits.py`, `member_budget_boost.py`, `api/subject_limits.py`, `api/admin_users.py` (a person's access and limits, a key's limits at 375), `api/teams.py` (505, 1053, the member budget), `api/team_requests.py:401`, `api/external.py` (`_save_team_budget`); tests `test_subject_limits.py`, `test_subject_limits_api.py`, `test_total_budget_follows.py`, `test_litellm_totals.py`, `test_member_budget_boost.py`.

**Consumes:** Task 1. **Produces:**
```python
def in_litellm(subject) -> bool                                          # not a default, not a group
def total_rate(subject, now: Totals, found: Found) -> dict               # as total_budget: the rule, else LiteLLM's
row["litellm"] of "*": + "tpm", "rpm"                                    # what LiteLLM applies
async def follow_litellm(db, subject, by, *, budget=..., period=..., rate: tuple[int | None, int | None] = UNCHANGED, held=..., at=...)
async def served_models(litellm, fresh: bool = False)                    # fresh for a group: its models may have changed just now
GET, PUT /api/admin/limits/groups/{group}                                # super users; 404 for a group nobody knows
```
`total_rate` leaves the table's answer.

- [ ] Tests first, replacing `test_defaults_have_no_rate_over_all_models` and the empty limits in `test_a_total_is_saved_in_both`:
  - saved for a team, each member, a member, a key, a person: the rule `*` and LiteLLM have the same TPM/RPM; for a default and a group only the rule, and LiteLLM is not called
  - LiteLLM refuses: 502, no rule changed
  - only LiteLLM has a value: it is shown as own; after another value is saved both have that; a rule and LiteLLM that differ are both in the row
  - the first total rate for each member: a member with 200 RPM in LiteLLM keeps 200 as an own rule, one with only an own budget follows the new value
  - LiteLLM changed on the other screens (a key's limits by an admin or a team admin, a person's limits beside their access, a member's budget with rates, the external API for teams): the rule follows where one applies, none is made where none does
  - `applied_budgets` and the list of members show the rate that applies, also one only the gateway has
  - a group: rows are its models and what still has a value; gray is the default of 개인; no spend; `list_own` leaves groups out and does not fail on them
  - an emptied group value is kept as "no limit" when the default or another group has one for that model, else the row goes
- [ ] Run, see them fail. Implement. Run the backend suite: only the known failures that need the local database. Commit in two: `feat(limits): save TPM and RPM over all models in the gateway and LiteLLM`, `feat(limits): give an access group its own budgets and limits`.

### Task 5: Groups of tens of thousands of people

**Files:** create `backend/app/services/group_members.py`, `backend/tests/test_group_members.py`; modify `api/access_groups.py`, `mcp/access.py`, `tests/test_access_groups_api.py` (the parts that expect `update_user` move to the real `db`), the MCP access tests.

**Consumes:** Task 1. **Produces:**
```python
CHUNK = 5000
async def add(litellm_db, group, user_ids) -> set[str]                   # those who did not have it; commits per chunk
async def add_ahead(litellm_db, group, emails: dict[str, str | None]) -> set[str]   # rows marked PREGRANT_MARKER
async def remove(litellm_db, group, user_ids: list[str] | None) -> int   # None: everybody
async def page_of(db, litellm_db, names: list[str], search: str, page: int, page_size: int) -> tuple[int, list[dict]]
GET /api/admin/access-groups                 groups in order, each + "is_default", "has_limits"
PUT /api/admin/access-group-order            {"names": [...]}
GET /api/admin/access-groups/{group}/users   ?page=1&page_size=50&search=   {group, total, page, page_size, users}
GET /api/admin/access-groups/model-users     ?model=&page=1&page_size=50&search=   {model, access_groups, total, page, page_size, users}
```

- [ ] Tests first:
  - the SQL does what `add_grant_entry` and `remove_grant_entry` do for `NULL`, `{}`, `{no-default-models}`, `{all-proxy-models}`, `{a}`, `{a,group}`: one test runs both over the same lists
  - 12,000 ids arrive in three chunks; a second run changes nobody; ids in small letters, twice, or impossible keep their statuses; `dry_run` writes nothing
  - a page has 50 people and the total; a search finds by id, name and email over all of them, and `%` and `_` are letters
  - order: unknown names are dropped, unlisted groups stay behind the listed ones, the default stays last wherever it was sent; a new group is saved right above the default
  - deleting: rules, place and grants go; the default group is a 409 that says to choose another one first; a group that is gone from LiteLLM but has values is listed with 0 models and can be deleted without calling LiteLLM; made again it has no values
- [ ] Run, see them fail. Implement. Run: pass. Commit `feat(access): list, order and fill groups of tens of thousands`.

### Task 6: A group for everyone

**Files:** create `backend/app/api/default_access_group.py`, `backend/tests/test_default_access_group.py`; modify `services/group_members.py`, `services/user_provisioning.py`, `app/main.py`, `tests/test_user_provisioning.py`.

**Consumes:** `save_default`, `group_order`, `add`. **Produces:**
```python
class Everyone(NamedTuple): gives: int; has_it: int; has_all: int; has_none: int; outside_keys: int
async def count_everyone(litellm_db, group) -> Everyone
async def give_everyone(litellm_db, group) -> int
GET /api/admin/default-access-group                {"group": str | null}
GET /api/admin/default-access-group/preview?group= Everyone as an object
PUT /api/admin/default-access-group                {"group": str | null, "give_now": bool} -> {"group", "given"}
```

- [ ] Tests first:
  - people with `NULL`, `{}`, `{deepseek-v3}`, `{everyone}`, `{all-proxy-models}`, `{no-default-models}`, `{}` with a key without a team, and `default_user_id`: counts are 3 gives, 1 has it, 1 all, 1 none, 1 outside key, `default_user_id` in none of them; afterwards only the first three changed, and a second run gives 0
  - without `give_now` nobody changes; another default only adds; someone taken out stays out until `give_now` is pressed again; `null` stops giving
  - a first login gets the group; so does someone granted ahead of time, beside what they have; not one set to no access, and not one who already has a key without a team; an unknown group is a 404
- [ ] Run, see them fail. Implement; the setting is committed before the first chunk. Run: pass. Commit `feat(access): give everyone the access of one group`.

### Task 7: The screen of the groups

**Files:** create `frontend/src/components/access-group-list.tsx`, `access-group-users.tsx`; modify `src/app/(app)/admin/access-groups/page.tsx`, `src/components/access-group-dialogs.tsx`, `src/components/subject-limits.tsx`, `src/lib/access-groups.ts`, `src/lib/subject-limits.ts`, `src/hooks/use-api.ts`, `src/hooks/use-subject-limits.ts`, `src/types/index.ts`, `src/app/(app)/admin/models/detail/[...modelName]/page.tsx`, messages; tests `access-groups.test.mjs`, `subject-limits.test.mjs`.

**Consumes:** Tasks 4, 5. **Produces:** `moved(names: string[], name: string, by: -1 | 1, last: string | null): string[]`, `LimitRow.budget_from`, `rate_from`, `litellm.tpm`, `litellm.rpm`; `LimitsTable.total_rate` and the texts `noTotalRate` go.

- [ ] Tests first: `moved` at both ends and with the default last; `changesOf` sends TPM/RPM of `*` for a default and a group; the note 기존 한도 of the total only when LiteLLM's rate differs.
- [ ] Implement what the spec draws: numbers and 기본 on the left, 순서 바꾸기 with up and down and 저장, "여러 그룹에 든 사람은 위에 있는 그룹의 값을 따릅니다."; the tab 예산·한도 with "그룹에 든 사람마다 이만큼씩 적용됩니다. 개인 키로 쓴 만큼만 셉니다."; 사용자 in pages of 50 with the server's search, in the model's detail too; the add dialog asks with `dry_run` who of the found people is in; deleting says "예산과 한도도 함께 지워집니다" and the default group has no delete button but the reason.
- [ ] Run the frontend checks: pass. Look at it in the built app, wide and at 375 px, in Korean and English. Commit `feat(portal): order access groups and set their budgets and limits`.

### Task 8: Everyone's access, and where a value comes from

**Files:** create `frontend/src/components/default-group-card.tsx`; modify `allocation-policies.tsx`, `default-limits.tsx`, `subject-limits.tsx`, `my-limits.tsx`, `src/lib/model-rate-limits.ts`, `src/app/(app)/keys/page.tsx`, `src/app/(app)/models/dashboard/page.tsx`, hooks, messages; tests `model-rate-limits.test.mjs`.

**Consumes:** Tasks 1, 4, 6. **Produces:** `totalRate(rules: RateLimit[], litellm: Rate): Rate` (the smaller of each), and lists of models without `*`.

- [ ] Tests first: `totalRate` with only a rule, only LiteLLM, both, and "no limit" on one side; `limitsOfKey`, `limitsOfUser`, `limitsInTeam` never list `*` as a model.
- [ ] Implement: the card under 신규 유저 자동 등록 with the counts of the spec (a line with 0 people is left out) and "모두에게 줄 모델을 바꾸려면 이 그룹의 모델을 고치세요."; groups with values under 개인마다, in order, each a link; the group's name under a gray value and "회색은 그룹이나 기본값에서 온 값입니다."; "LiteLLM은 팀 키까지 합쳐서 셉니다."; users' screens show the total TPM/RPM that applies.
- [ ] Run the frontend checks: pass. Look at the screens of an admin and of a user. Commit `feat(portal): choose the access everyone gets, and say which group a value is from`.

### Task 9: Proof and guide

**Files:** modify `docs/gateway-model-limits.md`. Scripts stay outside the repository.

- [ ] Real requests in the trial with LiteLLM 1.102 on groups made for this: 10, 50 and 200 of the spec as small amounts; a move to another group goes on with the spend; a team key is not held to the group; a total RPM is reached over two models, once with the gateway and once with LiteLLM alone. The values the user saved there stay.
- [ ] The gateway of `3c117da` with this backend, and this gateway with the backend of `3c117da`.
- [ ] 40,000 people in a copy of LiteLLM's table: each screen, giving to everyone, 5,000 at once. Expected: near the spec's 0.3 s, 0.04 s and 0.03 s.
- [ ] CPU and time of a call with six limits and six budgets; owners of 100,000 personal keys asked each minute. When that takes more than a tenth of a database core with 25 gateways, change the way, not the number.
- [ ] Both Redis kinds, the whole backend and frontend suites.
- [ ] The guide: group values and their order, who can set what, the table of what is held where, "6 limits and 6 budgets", 1 minute for a group change, the steps to take LiteLLM out. Commit `docs: groups, access for everyone and totals in the gateway`.
