import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/model-budgets.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { isUsedUp, money, parseMoney, rulesOf } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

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
