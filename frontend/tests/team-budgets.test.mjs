import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

// The module uses others. They are put in front, without the imports.
const read = (name) => readFile(new URL(`../src/lib/${name}.ts`, import.meta.url), "utf8");
const source = (await Promise.all(["budget-periods", "model-budgets", "people-limits", "team-budgets"].map(read))).map((x) => x.replace(/^import .*$/gm, "")).join("\n");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { filled } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

test("without a budget there is nothing to fill", () => {
  assert.equal(filled({ spent: 62.1, budget: null }), null);
});

test("how full a budget is, and from when on it asks for a look", () => {
  assert.deepEqual(filled({ spent: 400, budget: 1000 }), { percent: 40, state: null });
  assert.deepEqual(filled({ spent: 800, budget: 1000 }), { percent: 80, state: "near" });
  assert.deepEqual(filled({ spent: 20, budget: 20 }), { percent: 100, state: "used_up" });
});

test("the bar does not leave its place, and is not full before the budget is", () => {
  assert.equal(filled({ spent: 30, budget: 20 }).percent, 100);
  assert.deepEqual(filled({ spent: 499.99, budget: 500 }), { percent: 99, state: "near" });
});

test("a budget of nothing is used up from the start", () => {
  assert.deepEqual(filled({ spent: 0, budget: 0 }), { percent: 100, state: "used_up" });
});
