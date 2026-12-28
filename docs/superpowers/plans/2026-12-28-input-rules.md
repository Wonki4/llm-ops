# Input Rules Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A super admin says for a model which model answers by the length of the input, and apart from that for requests with images or files. The gateway calls that one, and the next longer one when it says the input is too long.

**Architecture:** `gateway/app/input_rules.py` reads the body, finds the rule of the called name and lists the models to try. `proxy.py` sends the request once per model through the way it already has (count, forward, settle), so limits and budgets see an ordinary call. The rules come with `GET /api/external/rate-limits`. The backend keeps one row per model, checks what is saved and tells what to mind. The model detail page gets one tab.

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy async, alembic, Next.js, next-intl, node:test.

**Spec:** `docs/superpowers/specs/2026-12-28-input-rules-design.md`

## Global Constraints

- Rules hang only on names LiteLLM has, and call only such names. No new names.
- POST to `chat/completions`, `completions`, `messages`, `responses` only. All else goes on without a byte changed.
- 1 to 5 rows a list, `up_to` ascending, the last row without one, neighbours differ, at least two different models in a rule. Refused with 400, or 502 when LiteLLM does not list its models. Messages in English.
- Guess: ASCII 4 characters a token, all others 1.1. An image or file is 1,000 tokens.
- Only a 400 with `ContextWindowExceededError` goes on to the next row.
- Header of the answer: `x-gateway-model`.
- No request asks the backend anything new. A gateway without Redis has the rules too.
- Old and new versions of gateway and backend work together.
- Screen words: **입력별 모델**, 최고 관리자, TPM before RPM, never "한도" alone for a setting. Personal and team things stay apart.
- LiteLLM's database is read only when the tab opens and when somebody saves.

## Review Focus

- A model with a Korean or odd name behind a rule: the header must not break the answer.
- A body with the rule's name but odd JSON: no body, a list, `model` that is no string, a key twice, absurd nesting, lone surrogates.
- A refused try whose hold stays, or a client that leaves between two tries.
- A rule whose models are gone from LiteLLM, all or some of them, and a rule on a name that is gone.
- 1,000 models in the picker, and a rule somebody else saved while the form was open.

---

### Task 1: Which model answers

**Files:** Create `gateway/app/input_rules.py`, `gateway/tests/test_input_rules.py`. Modify `gateway/app/limit_rules.py` (`Rules`, `_read_rules`), `gateway/tests/limit_state.py` (`PlayedBackend.input_rules`).

**Interfaces, produces:**
- `limit_rules.InputRule(text, media)`: tuples of `(up_to | None, model)`, `media` may be None. `Rules.input_rules: dict[str, InputRule]`. `Rules.input_rule(name) -> tuple[str, InputRule] | None`: the name LiteLLM means, and its rule. `limit_rules.current_rules()` (was `_current_rules`).
- `input_rules.measure(payload) -> tuple[int, int]`: tokens of the input, and how many images and files.
- `input_rules.Choice(models, called, payload, raw)` with `body(model) -> bytes`; `async input_rules.choose(path, in_query, headers, body) -> Choice | None`.

- [ ] Measure tool definitions with the copied tokenizers: values only, or as JSON. Take what is nearer and write it into the spec.
- [ ] Tests, `measure`: Korean, English, both; tools; a system text in blocks; token numbers in `prompt`; base64 does not count as text; the 12 shapes with images or files and the 7 without from the trial.
- [ ] Tests, `choose`: at, below and above `up_to`; the media list, and without one the text list; the called model itself keeps the bytes; only `model` changes; `claude-router-` and `[1m]`; no choice for an id, a comma list, `model` in the query, a form, `previous_response_id`, `conversation`, other paths, broken bodies; rows whose model is gone are skipped, all gone means as called; nothing known about LiteLLM means all are there; a name that is gone has no rule; the same model is tried once.
- [ ] Tests, rules: an answer without `input_rules` is none; `media` null.
- [ ] See them fail, implement, see them pass, run the suite, commit.

### Task 2: On the way to LiteLLM

**Files:** Modify `gateway/app/proxy.py`, `gateway/app/metering.py` (the path inside `/v1` as a function both use), `gateway/tests/test_proxy_limits.py` (without Redis the backend is asked for rules now). Create `gateway/tests/test_proxy_input_rules.py`.

**Interfaces:** `metering.inside(base_url, target) -> str | None`; `proxy._send(request, target_url, headers, body) -> Response` (count and forward once).

- [ ] Tests: four paths, streaming or not, get the right `model`, and nothing else changes; the answer says `x-gateway-model`, also a refused one, also with a Korean name; no rule means no header; content-length fits.
- [ ] Tests: too long goes on; the last error comes back; another 400, a 429 and a 500 do not go on; 200 with the words in the text does not go on.
- [ ] Tests with Redis: tokens and money count on the model that answered; the first one has 1 request, 0 tokens, 0 money and nothing held; over all models 2 requests; the next model's limit or budget refuses; a client that leaves while the second try runs leaves nothing held.
- [ ] Without Redis the rules work, and the backend is asked for them only for the four paths.
- [ ] See them fail, implement, see them pass. Time 100,000 characters with and without a rule. Suite on both kinds of Redis, commit.

### Task 3: Save the rules and send them

**Files:** Create `backend/app/db/models/custom_input_rule.py`, `backend/migrations/versions/081_input_rules.py`, `backend/app/services/input_rules.py`, `backend/app/api/input_rules.py`, `backend/tests/test_input_rules_api.py`. Modify `backend/app/db/models/__init__.py`, `backend/app/main.py`, `backend/app/api/model_rate_limits.py`, `backend/app/api/models_catalog.py` (`model_summary`), `backend/tests/conftest.py`.

**Interfaces:**
- `CustomInputRule(model, text_steps, media_steps, updated_by, updated_at)`; a step is `{"up_to": int | None, "model": str}`.
- `GET|PUT|DELETE /api/admin/input-rules?model=`, `POST /api/admin/input-rules/check?model=`. Body `{"text": [step], "media": [step] | null}`.
- Answer of GET, PUT and DELETE: `{"rule": {"text", "media", "updated_by", "updated_at"} | null, "called_by": [name], "models": [name] | null, "cautions": [...]}`. Check answers `{"cautions": [...]}`.
- `rate-limits` gets `"input_rules": {name: {"text": [[up_to, model]], "media": [[...]] | null}}`.
- `model_summary` gets `"input_rule": {"text", "media"} | null`.

- [ ] Tests: each refused rule with its message; a user and a team manager get 403; 502; save, change, delete; `called_by`; LiteLLM away: the rule is shown and `models` is null; the gateway's answer has the rules and all old fields.
- [ ] See them fail, implement, see them pass. Migration up and down on a throwaway database, and models equal to the migration. Suite, commit.

### Task 4: What to mind

**Files:** Modify `backend/app/services/input_rules.py`, `backend/app/api/input_rules.py`, `backend/app/api/admin_teams.py` (the condition "may use a model" as a function). Test in `test_input_rules_api.py`.

**Interfaces:** `cautions` are `{"kind", "model", ...}` with `teams` (`count`), `groups` (`groups`), `over_limit` (`up_to`, `max_input`), `not_for_images`, `images_lost`, `mode` (`mode`, `called_mode`), `no_tools`, `gone`.

- [ ] Tests: each kind when it is so, and not when it is not; a team through everything, by name, by a model access group, by an inherited group; the same count as the assignments tab; one query however many models.
- [ ] See them fail, implement, see them pass, suite, commit.

### Task 5: The screens

**Files:** Create `frontend/src/lib/input-rules.ts`, `frontend/src/hooks/use-input-rules.ts`, `frontend/src/components/model-input-rules.tsx`, `frontend/tests/input-rules.test.mjs`. Modify the model detail page, the user's model page, `use-api.ts` (`ModelSummary`), `messages/ko.json`, `messages/en.json`.

- [ ] Tests of the lib: draft from a rule and back; a row added and removed; what is wrong with a draft and where; the sentence for users.
- [ ] The tab: no rule shows one sentence and **규칙 만들기**; rows with a number and a model picked by typing; the check box for images and files; **저장** checks first, and with something to mind it shows that and the button says **그대로 저장**; **규칙 없애기** asks once.
- [ ] tsc, eslint, build, node tests. Look at it with played data: empty, both lists, errors, cautions, 390 px, dark, English, keyboard.
- [ ] Commit.

### Task 6: All of it together

- [ ] Throwaway containers: LiteLLM 1.102.0 with its database, played model servers that refuse long inputs as vLLM and SGLang do, the backend, the new gateway with Redis and without. Short, long, with an image, Korean near the edge, refused and sent on, streaming, budget sums, a changed rule arrives.
- [ ] A real vLLM or SGLang only if one runs on this computer. Otherwise say it is not tried.
- [ ] One fresh reviewer for the whole branch, fixes, spec brought up to date, suites once more.
