import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

// The module uses another. It is put in front, without the imports.
const read = (name) => readFile(new URL(`../src/lib/${name}.ts`, import.meta.url), "utf8");
const source = (await Promise.all(["budget-periods", "model-budgets"].map(read))).map((x) => x.replace(/^import .*$/gm, "")).join("\n");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { budgetRows, hasBudget, isUsedUp, money, oldBudget, parseMoney } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

test("an amount is dollars with at most two decimals, empty means unlimited", () => {
  assert.equal(parseMoney(""), null);
  assert.equal(parseMoney("  "), null);
  assert.equal(parseMoney("$1,000.50"), 1000.5);
  assert.equal(parseMoney("0"), 0);
  assert.equal(parseMoney("999999999.99"), 999999999.99);
  for (const bad of ["-1", "1.234", "abc", "1e3", "10000000000", "$", "1.", ".5", "1000000000"]) assert.equal(parseMoney(bad), undefined, bad);
});

test("a small amount does not look like nothing", () => {
  assert.equal(money(32.1), "$32.10");
  assert.equal(money(0), "$0.00");
  assert.equal(money(0.001), "$0.01");
  assert.equal(money(0.0099), "$0.01");
  assert.equal(money(1234567.891), "$1,234,567.89");
});

test("what is just below the budget does not look like all of it", () => {
  assert.equal(money(49.999), "$49.99");
  assert.equal(money(0.29), "$0.29");
  assert.equal(money(1.15), "$1.15");
});

const row = (more) => ({ model: "A", spent: 0, budget: null, period: "1mo", source: null, rule_id: null, ...more });

test("a budget is used up when the gateway blocks: at the amount, and from the start at $0", () => {
  assert.equal(isUsedUp(row({ spent: 49.99, budget: 50 })), false);
  assert.equal(isUsedUp(row({ spent: 50, budget: 50 })), true);
  assert.equal(isUsedUp(row({ spent: 0, budget: 0 })), true);
  assert.equal(isUsedUp(row({ spent: 50, budget: null })), false);
  assert.equal(isUsedUp(row({ spent: null, budget: 50 })), false);
});

const subject = (scope, models) => ({ scope, team_id: "", user_id: "", key_hash: "", team_alias: null, key_alias: null, models });

test("a subject with only unlimited rules has no budget to show", () => {
  assert.equal(hasBudget(undefined), false);
  assert.equal(hasBudget(subject("user", [row({ model: "*", rule_id: "r", source: "exception" }), row({ spent: 3 })])), false);
  assert.equal(hasBudget(subject("user", [row({ spent: 3 }), row({ model: "B", budget: 0 })])), true);
});

const litellm = (max_budget, spend = 0, budget_duration = "1mo") => ({ max_budget, spend, budget_duration });

test('LiteLLM\'s "unlimited" is not shown beside a new budget, and its budget is called the old one', () => {
  const limited = subject("team", [row({ budget: 5 })]);
  const open = subject("team", [row({ rule_id: "r", source: "exception" })]);
  assert.equal(oldBudget(litellm(null), undefined), "only");
  assert.equal(oldBudget(litellm(100), open), "only");
  assert.equal(oldBudget(litellm(null), limited), "hidden");
  assert.equal(oldBudget(litellm(100), limited), "beside");
  assert.equal(oldBudget(litellm(0), limited), "beside");
});

test("the same budget in LiteLLM is not shown a second time, unless only LiteLLM blocks", () => {
  const total = (budget, spent) => subject("team", [row({ model: "*", budget, spent })]);
  assert.equal(oldBudget(litellm(50, 12), total(50, 10)), "hidden");
  assert.equal(oldBudget(litellm(50, 50), total(50, 10)), "beside");
  assert.equal(oldBudget(litellm(50, 51), total(50, 50)), "hidden");
  assert.equal(oldBudget(litellm(60, 12), total(50, 10)), "beside");
  assert.equal(oldBudget(litellm(50, 12, "30d"), total(50, 10)), "hidden");
  assert.equal(oldBudget(litellm(50, 12, "1d"), total(50, 10)), "beside");
  assert.equal(oldBudget(litellm(50, 12, null), total(50, 10)), "beside");
});

test("LiteLLM's budget of a person counts their team keys too, so it is shown even with the same amount", () => {
  assert.equal(oldBudget(litellm(50, 12), subject("user", [row({ model: "*", budget: 50, spent: 10 })])), "beside");
});

test("a person sees what the total leaves out apart from what is in it", () => {
  const row = (model, spent, budget = null, without = []) => ({ model, spent, budget, without });
  const names = (rows, mayCall) => budgetRows(rows, mayCall).map((part) => part.map((x) => x.model));
  const rows = [row("*", 6, 20, ["B", "C", "D"]), row("A", 4), row("B", 4), row("C", 0), row("D", 0, 5), row("E", 2, 5)];
  assert.deepEqual(names(rows, () => true), [["*", "E"], ["B", "C", "D"]]);
  // A mark for everyone may be about a model that this person cannot call. What was spent on it is said all the same.
  assert.deepEqual(names(rows, () => false), [["*", "E"], ["B"]]);
  // Without a total nothing is outside of it.
  assert.deepEqual(names([row("B", 4, 5)], () => true), [["B"], []]);
});
