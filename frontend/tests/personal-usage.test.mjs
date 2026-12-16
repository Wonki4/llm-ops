import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/personal-usage.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { personalBudget, personalKeys, spendWindow, sumSpend } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const key = (token, team_id, spend, extra = {}) => ({ token, team_id, personal: team_id === null, spend, budget_duration: null, budget_reset_at: null, ...extra });

test("the personal budget is measured with the user row's spend, the number LiteLLM blocks on", () => {
  assert.deepEqual(personalBudget({ spend: 42.1, max_budget: 50 }), { spend: 42.1, maxBudget: 50, percent: 84.2, remaining: 7.9, exceeded: false });
});
test("a spent budget is shown as full and blocked, never as a negative remainder", () => {
  assert.deepEqual(personalBudget({ spend: 60, max_budget: 50 }), { spend: 60, maxBudget: 50, percent: 100, remaining: 0, exceeded: true });
  assert.equal(personalBudget({ spend: 50, max_budget: 50 }).exceeded, true);
});
test("without a limit there is nothing to fill or run out of", () => {
  assert.deepEqual(personalBudget({ spend: 3, max_budget: null }), { spend: 3, maxBudget: null, percent: 0, remaining: null, exceeded: false });
  assert.deepEqual(personalBudget(undefined), { spend: 0, maxBudget: null, percent: 0, remaining: null, exceeded: false });
  assert.equal(personalBudget({ spend: 0, max_budget: 0 }).percent, 100);
});
test("personal keys are the team-less ones, and their spend adds up apart from team keys", () => {
  const keys = [key("a", null, 3.2), key("b", "team-1", 12.8), key("c", null, 0.45)];
  assert.deepEqual(personalKeys(keys).map((k) => k.token), ["a", "c"]);
  assert.equal(sumSpend(personalKeys(keys)), 3.65);
  assert.deepEqual(personalKeys(undefined), []);
  assert.equal(sumSpend([]), 0);
});
test("spend returns to zero only on a row with a budget cycle", () => {
  assert.deepEqual(spendWindow(key("a", null, 1)), { kind: "cumulative" });
  assert.deepEqual(spendWindow(key("a", null, 1, { budget_duration: "30d", budget_reset_at: "2027-01-01T00:00:00+00:00" })),
    { kind: "cycle", duration: "30d", resetAt: "2027-01-01T00:00:00+00:00" });
  assert.deepEqual(spendWindow({ budget_duration: "7d" }), { kind: "cycle", duration: "7d", resetAt: null });
  assert.deepEqual(spendWindow(undefined), { kind: "cumulative" });
});
