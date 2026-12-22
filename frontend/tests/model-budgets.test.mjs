import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/model-budgets.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { budgetsInTeam, hasBudget, isUsedUp, money, oldBudget, parseMoney, rulesOf } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

test("an amount is dollars with at most two decimals, empty means unlimited", () => {
  assert.equal(parseMoney(""), null);
  assert.equal(parseMoney("  "), null);
  assert.equal(parseMoney("$1,000.50"), 1000.5);
  assert.equal(parseMoney("0"), 0);
  assert.equal(parseMoney("1000000000"), 1e9);
  for (const bad of ["-1", "1.234", "abc", "1e3", "10000000000", "$", "1.", ".5", "1000000000.01"]) assert.equal(parseMoney(bad), undefined, bad);
});

test("a small amount does not look like nothing", () => {
  assert.equal(money(32.1), "$32.10");
  assert.equal(money(0), "$0.00");
  assert.equal(money(0.001), "<$0.01");
  assert.equal(money(1234567.891), "$1,234,567.89");
});

test("what is just below the budget does not look like all of it", () => {
  assert.equal(money(49.999), "$49.99");
  assert.equal(money(0.29), "$0.29");
  assert.equal(money(1.15), "$1.15");
});

const row = (more) => ({ model: "A", spent: 0, budget: null, source: null, rule_id: null, ...more });

test("a budget is used up when the gateway blocks: at the amount, and from the start at $0", () => {
  assert.equal(isUsedUp(row({ spent: 49.99, budget: 50 })), false);
  assert.equal(isUsedUp(row({ spent: 50, budget: 50 })), true);
  assert.equal(isUsedUp(row({ spent: 0, budget: 0 })), true);
  assert.equal(isUsedUp(row({ spent: 50, budget: null })), false);
  assert.equal(isUsedUp(row({ spent: null, budget: 50 })), false);
});

test("a new exception can start from the budgets of a page, not from models that only cost money", () => {
  const subject = { scope: "team", team_id: "x", user_id: "", key_hash: "", team_alias: null, key_alias: null };
  const rules = rulesOf([{ ...subject, models: [row({ model: "*", budget: 50, rule_id: "r", source: "default" }), row({ spent: 3 })] }]);
  assert.deepEqual(rules, [{ model: "*", scope: "team", team_id: "x", user_id: "", key_hash: "", budget: 50 }]);
});

const subject = (scope, models) => ({ scope, team_id: "", user_id: "", key_hash: "", team_alias: null, key_alias: null, models });

test("a subject with only unlimited rules has no budget to show", () => {
  assert.equal(hasBudget(undefined), false);
  assert.equal(hasBudget(subject("user", [row({ model: "*", rule_id: "r", source: "exception" }), row({ spent: 3 })])), false);
  assert.equal(hasBudget(subject("user", [row({ spent: 3 }), row({ model: "B", budget: 0 })])), true);
});

test("a team and the user in it stand side by side, all models together first", () => {
  const team = subject("team", [row({ model: "*", budget: 1000, spent: 700 }), row({ model: "b", spent: 700 })]);
  const mine = subject("team_user", [row({ model: "a", budget: 80 }), row({ model: "b", spent: 4 })]);
  assert.deepEqual(budgetsInTeam([mine, team]), [
    { model: "*", team: team.models[0], team_user: undefined },
    { model: "a", team: undefined, team_user: mine.models[0] },
    { model: "b", team: team.models[1], team_user: mine.models[1] },
  ]);
  assert.deepEqual(budgetsInTeam([mine]).map((x) => x.model), ["a", "b"]);
});

test("a team in which nothing is limited shows no budgets", () => {
  assert.deepEqual(budgetsInTeam([subject("team", [row({ model: "*", rule_id: "r", source: "exception" })])]), []);
  assert.deepEqual(budgetsInTeam([]), []);
});

test('LiteLLM\'s "unlimited" is not shown beside a new budget, and its budget is called the old one', () => {
  const limited = subject("user", [row({ budget: 5 })]);
  const open = subject("user", [row({ rule_id: "r", source: "exception" })]);
  assert.equal(oldBudget(null, undefined), "only");
  assert.equal(oldBudget(100, open), "only");
  assert.equal(oldBudget(null, limited), "hidden");
  assert.equal(oldBudget(100, limited), "beside");
  assert.equal(oldBudget(0, limited), "beside");
});
