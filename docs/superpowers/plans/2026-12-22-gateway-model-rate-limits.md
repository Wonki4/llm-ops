# Gateway Model Rate Limits Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A super user sets per-model RPM and TPM for a user, a user inside a team, a key and a team, and the inference gateway enforces all four.

**Architecture:** Rules are rows in the portal database. The gateway sends the key's hash and the model name to the backend, gets back the rules that apply, and counts in Redis with one Lua script that checks every limit before it adds to any. Token usage is reserved up front and corrected when the response ends. Without a Redis address the gateway behaves exactly as today.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, redis-py asyncio, pytest, Next.js 16, React Query, next-intl.

**Spec:** `docs/superpowers/specs/2026-12-22-gateway-model-rate-limits-design.md`

## Global Constraints

- Table `custom_model_rate_limit`, migration `076_model_rate_limits`, down revision `075_merge_prices_and_llmd`.
- Scopes, the same four strings everywhere: `user`, `team_user`, `key`, `team`.
- Subject columns `team_id`, `user_id`, `key_hash` are not null and default to the empty string. All empty means the default rule.
- Most specific rule wins and replaces the default as a whole. An empty RPM or TPM means unlimited. The smallest accepted number is 1. Model `*` is refused with 422.
- Rules are cached 30 seconds in the gateway, and used up to 600 seconds old when the backend cannot answer.
- Reservation: input characters / 4 plus the requested maximum output, at most 1,000 output tokens. Never more than the limit itself.
- Counting windows are clock minutes from Redis `TIME`.
- Redis or backend trouble never blocks a request.
- 429 text: `Rate limit reached for model A: 100 requests per minute per user. Try again in 23 seconds.`
- Raw keys never leave the gateway for the backend and are never logged. Only super users change rules.
- Do not edit `model_demand.py`, `model_deployments.py`, `deployment_capacity.py`, `capacity_*.py`, `model-demand.tsx` or `deployment-capacity.tsx`: another branch owns them.
- Translations: ko and en edited together as text edits.
- `pytest` means `/Users/wongibaek/Documents/litellm-ops/backend/.venv/bin/python -m pytest -q -p no:cacheprovider`.
- Do not touch the user's compose stack or `litellm_portal_main`. Do not push.

## Decisions Beyond the Spec

1. A `model` query parameter overrides the body on LiteLLM's chat route, so a request is counted against the models in both places.
2. The comma list is counted per name, and the same name twice counts twice.
3. An empty default is no rule, so saving it deletes the row. An empty exception is kept: it means unlimited.
4. Key exceptions are made on the user page, where the keys are listed. The model tab makes the other three kinds.
5. A request whose model cannot be read is passed on. LiteLLM refuses it.
6. A finished response without usage counts 0 tokens.
7. Another process may count a request that a limit in LiteLLM then refuses. It keeps its RPM and gets its tokens back.

## Review Focus

- A client sends two different keys in two headers: the counted key must be the one LiteLLM uses.
- A chat stream client that did not ask for usage must see the same events as today, also when an event is split across network chunks.
- The rewritten body is longer than the original: the client's `content-length` must not be forwarded.
- A request with a maximum output larger than the TPM limit must pass when nothing was used yet.
- A response that starts in one minute and ends in the next must count in the later minute only.

---

### Task 1: Rules table and selection

**Files:** Create `backend/app/db/models/custom_model_rate_limit.py`, `backend/migrations/versions/076_model_rate_limits.py`, `backend/app/services/model_rate_limits.py`, `backend/tests/test_model_rate_limits.py`. Modify `backend/app/db/models/__init__.py`.

**Produces:**
- `CustomModelRateLimit(id, model, scope, team_id, user_id, key_hash, rpm, tpm, updated_by, updated_at)`
- `Caller(user_id: str, team_id: str, key_hash: str)`
- `subject_error(scope, team_id, user_id, key_hash) -> str | None`
- `pick(rules, caller) -> dict[str, rule]`, keyed by scope
- `counted_as(scope, caller) -> str`, the subject the gateway counts under

- [ ] Tests: precedence for each scope, an exception with an empty TPM does not inherit the default, a personal key gets `user` and `key` only, a key without a user gets `key` and `team` only, malformed subjects are refused.
- [ ] Implement, run, commit.

### Task 2: Admin, caller and gateway endpoints

**Files:** Create `backend/app/api/model_rate_limits.py`, `backend/tests/test_model_rate_limits_api.py`. Modify `backend/app/main.py`, `backend/app/api/external.py`.

**Produces:**
- `GET /api/admin/model-rate-limits?model=` → `{rules, litellm}`; `litellm` lists key and team limits for the model that still live in LiteLLM
- `GET /api/admin/model-rate-limits/applied?user_id=` or `?team_id=` → `{limits: [{model, scope, team_id, team_alias, key_hash, key_alias, rpm, tpm, source, rule_id}]}`
- `PUT /api/admin/model-rate-limits`, `DELETE /api/admin/model-rate-limits/{id}`
- `GET /api/me/model-rate-limits`, the same rows for the caller
- `POST /api/external/rate-limits {key_hash, model}` → `{limits: [{scope, subject, rpm, tpm}]}`

- [ ] Tests on a throwaway Postgres through `RATE_LIMIT_TEST_DATABASE_URL`, permission tests without a database.
- [ ] Implement, run the backend suite, commit.

### Task 3: Counting in the gateway

**Files:** Create `gateway/app/rate_limit.py`, `gateway/tests/test_rate_limit.py`. Modify `gateway/app/config.py`, `gateway/pyproject.toml`.

**Produces:**
- `Limit(scope, subject, model, rpm, tpm)`
- `is_enabled() -> bool`
- `rules_for(key_hash, model) -> list[Limit]`
- `acquire(limits, estimate) -> Reservation | Refusal`; `Refusal(limit, dimension, retry_after)`
- `settle(reservation, tokens) -> None`

- [ ] Tests on a real Redis through `RATE_LIMIT_TEST_REDIS_URL`: the 100/60/30 example, 200 concurrent requests pass exactly the limit, a refused request adds nothing, settle in the same and in a later minute, Redis down passes, stale rules when the backend is down.
- [ ] Implement, run, commit.

### Task 4: Reading requests and usage

**Files:** Create `gateway/app/usage.py`, `gateway/tests/test_usage.py`.

**Produces:**
- `estimate(path, body) -> int`
- `total_tokens(payload) -> int | None`
- `StreamUsage(strip: bool)` with `feed(chunk) -> bytes`, `flush() -> bytes`, `tokens -> int | None`

- [ ] Tests for the five formats with the payloads observed from LiteLLM 1.102.0, events split at every byte, CRLF separators, base64 images left out of the estimate.
- [ ] Implement, run, commit.

### Task 5: Proxy wiring

**Files:** Modify `gateway/app/proxy.py`. Create `gateway/tests/test_proxy_limits.py`.

- [ ] Tests: off means byte-identical forwarding, the key LiteLLM would use is counted and the others are dropped, query model, comma models, form model, 429 shapes for OpenAI and Anthropic, `Retry-After`, injected usage is stripped, failed calls give tokens back, an aborted stream keeps the reservation.
- [ ] Implement, run, commit.

### Task 6: Screens

**Files:** Create `frontend/src/lib/model-rate-limits.ts`, `frontend/tests/model-rate-limits.test.mjs`, `frontend/src/hooks/use-model-rate-limits.ts`, `frontend/src/components/model-rate-limits.tsx`. Modify the model detail, admin user, admin team and my keys pages, `frontend/messages/ko.json`, `frontend/messages/en.json`.

- [ ] Node tests for parsing and grouping, then the "한도" tab, the user and team cards and the read-only card on my keys.
- [ ] `npx tsc --noEmit`, `npx eslint` on changed files, `node --test tests/*.test.mjs`, build, and the screens with mocked responses in both languages.
- [ ] Commit.

### Task 7: Deployment settings

**Files:** Create `deploy/kustomize/base/redis-deployment.yaml`, `deploy/kustomize/base/redis-service.yaml`, `docs/gateway-model-limits.md`. Modify `deploy/kustomize/base/kustomization.yaml`, the three overlays, `docker-compose.yml`, `.env.example`.

- [ ] Render each overlay with `kubectl kustomize` and check the compose file with `docker compose config -q`.
- [ ] Commit.

### Task 8: Whole flow and review

- [ ] Throwaway gateway, backend, LiteLLM, Postgres and Redis with a fake model server: the example from the spec, a streaming TPM limit, Redis stopped in the middle.
- [ ] A fresh reviewer reads the whole branch. Fix what matters, each fix with a test that failed first.
