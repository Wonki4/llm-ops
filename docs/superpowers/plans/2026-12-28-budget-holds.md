# Budget Holds Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The gateway holds the expected money of a call against its budgets while the call runs, so that calls at the same time no longer go over a budget together.

**Architecture:** `app/holds.py` works out what a call may cost and what an answer teaches. The check script in `rate_limit.py` reads what is usual for the key, adds what is held to what was spent, and holds the money. The charge script in `spend.py` lets go of it in the same numbered batch that adds the real cost. `metering.py` sees to it that every admitted call lets go exactly once.

**Tech Stack:** Python 3.11, FastAPI, redis-py asyncio, Lua in Redis 6 or newer, single or cluster.

**Spec:** `docs/superpowers/specs/2026-12-28-budget-holds-design.md`

## Global Constraints

- Only `gateway/` and documents change. No portal, no migration, no new setting.
- No round trip to Redis more than today. A call without a budget does the same in Redis as today.
- All that one script touches is in the part of the call (`app.shards`), so it works in a cluster.
- `held:<10 minute number>` by the clock of Redis, read: this one and the one before, gone after 3 days. `usual:<day number>`, gone after 2 days.
- Share = (paid + 1,000 x start) / (guessed + 1,000), at most 10. A new answer weighs one fifth. Without an average: share 1, output 1,000.
- Refusal: 429, code `budget_in_use`, `Retry-After: 5`, no `x-should-retry`. Text: `Budget almost reached for model glm-5: calls in progress hold what is left of $50.00 per month per user (personal keys). Try again in 5 seconds.`
- Nothing a client sends becomes part of a Redis key or a script argument unless LiteLLM lists it. Unlisted models share the name `?`.
- Redis commands of version 6 only: no `EXPIRE ... NX`.

## Review Focus

- A call that leaves the gateway in a way nobody listed (an exception while the request is built, while an answer is unpacked, a cancelled handler): the hold must be gone right after.
- Prices of 0, no price, a list of a free and a paid model: no division by zero, and the paid budget still holds.
- A gateway that is stopped while whole answers are still awaited: nothing stays held.
- A batch that is sent again after a lost answer: money added once, let go once.
- One tiny answer before a burst of large calls, and an answer of nonsense size: the next call must neither be held for ten times its cost nor break the script.

---

### Task 1: What a call may cost

**Files:** Create `gateway/app/holds.py`, `gateway/tests/test_holds.py`. Modify `gateway/app/usage.py` (`Expected`), `gateway/app/cost.py`, `gateway/app/limit_rules.py` (`Rules`). Test also in `test_usage.py`.

**Interfaces, produces:**
- `Expected.most: int | None`, the output a request allows: its limit times `n`, 0 on routes without output, `None` when it does not say.
- `Rules.dearest: dict[str, tuple[float, ...]]` by model; `cost.dearest(rules, models) -> tuple[float, ...]`; `Cost.price`.
- `holds.Call(models, usual, times, is_called, input, most, price, share, output)`; `holds.calls_of(rules, key_hash, models, calls, likely) -> list[Call]`.
- `holds.Held(slot: int, amounts: dict[str, int])`, `holds.Lesson(usual, keep, paid, guessed, output, start)`, `holds.lesson_of(calls, cost) -> Lesson | None`, `Lesson.then(later) -> Lesson`.
- `holds.field_of(budget) -> str`, `holds.usual_keys(now) -> tuple[str, str]`, `holds.forget()`.

- [ ] Tests: the limit with `n`; no limit; embeddings; the dearest price of two deployments and of an alias; a name for two models; an unlisted name is `?`; a price of 0, a negative one and NaN; start from the average of a model and without one; a cheaper deployment and cached input lower `paid`; two lessons joined give what one after the other gives.
- [ ] See them fail, implement, see them pass, run the suite, commit.

### Task 2: Hold when a call is let through

**Files:** Modify `gateway/app/rate_limit.py`. Test `gateway/tests/test_rate_limit.py`.

**Interfaces:** `acquire(claims, budgets=(), calls=(), *, skip_missing=False)`; `Reservation.held: Held | None`; `InUse(budget)`.

- [ ] Tests: 5 calls of $0.30 on $1 pass 4; what was spent and is held add up; a refused call holds nothing, by a budget and by RPM; a used-up budget is named before one in use; what is usual lowers and raises the amount, today's before yesterday's; output never above `most`; a fallback is held on its model and not on all models; a model named twice is held twice; a missing total still gets the hold; the bucket before counts, older ones do not; 200 at once through two shards' worth of people hold exactly.
- [ ] See them fail, implement, see them pass, run the suite on both kinds of Redis, commit.

### Task 3: Let go when a call ends

**Files:** Modify `gateway/app/spend.py`. Test `gateway/tests/test_spend.py`.

**Interfaces:** `charge(key_hash, owner, cost: Cost | None, now, held: Held | None = None, lesson: Lesson | None = None) -> Future`.

- [ ] Tests: the cost comes and the hold goes in one step; without a cost nothing reaches the list; an answer lost on the way lets go once; never below 0 after Redis was emptied; what is usual is written, moved from yesterday, and joined during an outage; an outage takes memory per caller.
- [ ] See them fail, implement, see them pass, run the suite on both kinds of Redis, commit.

### Task 4: Every call lets go

**Files:** Modify `gateway/app/metering.py`, `gateway/app/proxy.py`, `gateway/tests/limit_state.py`. Test `gateway/tests/test_proxy_budgets.py`.

**Interfaces:** `Meter.close()`: lets go of what is still held, at once and without waiting. `metering.finish()` waits for every admitted call.

- [ ] Tests: 100 calls at once stay within the budget; the refusal in both formats; after a retry the budget can be used up; for each way a call can end nothing stays held; a header with Korean letters; an answer that cannot be unpacked; a cancelled handler; a stream that nobody reads; names Redis cannot take; a free model beside a paid one; a call over midnight is seen in the new period; stopping while whole answers are awaited.
- [ ] See them fail, implement, see them pass, run the suite on both kinds of Redis, commit.

### Task 5: The guide

**Files:** Modify `docs/gateway-model-limits.md`: how money is counted, the new refusal, memory, trouble.

- [ ] Write, commit.

### Task 6: Try it for real

- [ ] Two real gateways, backend, LiteLLM and a Redis cluster: $1 with $0.02 a call, 20 and 100 at once, at most $1.05. A gateway killed: free after 20 minutes of a moved clock. The nine weeks again: sums exact. Speed before and after.
- [ ] Whole-branch review by a fresh reviewer, one pass of fixes.
