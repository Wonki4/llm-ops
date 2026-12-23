import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/budget-periods.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { draftOf, fromLitellm, isShorter, periodOf, problemOf } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const custom = (count, unit) => ({ choice: "custom", count, unit });

test("a period can be put into the inputs and read from them again", () => {
  assert.deepEqual(draftOf("1d"), { choice: "1d", count: "", unit: "d" });
  assert.deepEqual(draftOf("10d"), custom("10", "d"));
  assert.deepEqual(draftOf("6h"), custom("6", "h"));
  for (const period of ["1d", "7d", "1mo", "2d", "90d", "1h", "12h", null]) assert.equal(periodOf(draftOf(period)), period);
});

test("a number of days that has a name of its own is chosen by that name", () => {
  assert.deepEqual(["1", "7", "30"].map((x) => problemOf(custom(x, "d"))), ["1d", "7d", "1mo"]);
  for (const count of ["1", "7", "30"]) assert.equal(periodOf(custom(count, "d")), undefined);
});

test("only days from 2 to 90 and hours that divide a day can be chosen", () => {
  for (const bad of ["", "0", "91", "1.5", "-3", "x", "007"]) {
    assert.equal(problemOf(custom(bad, "d")), "range", bad);
    assert.equal(periodOf(custom(bad, "d")), undefined, bad);
  }
  assert.equal(periodOf(custom(" 10 ", "d")), "10d");
  for (const bad of ["5", "24", "", "0"]) assert.equal(periodOf(custom(bad, "h")), undefined, bad);
  assert.equal(problemOf(custom("10", "d")), null);
  assert.equal(problemOf(draftOf("1mo")), null);
});

test("LiteLLM has several words for the same period", () => {
  assert.deepEqual(["30d", "1mo", "24h", "1w", "7d", "10d", null].map(fromLitellm), ["1mo", "1mo", "1d", "7d", "7d", "10d", null]);
});

test("a shorter period makes LiteLLM start again, and so does the first one", () => {
  assert.equal(isShorter("1d", "1mo"), true);
  assert.equal(isShorter("12h", "1d"), true);
  assert.equal(isShorter("7d", "10d"), true);
  assert.equal(isShorter("1mo", "7d"), false);
  assert.equal(isShorter("1mo", "90d"), true);
  assert.equal(isShorter("1d", "1d"), false);
  assert.equal(isShorter("1d", null), true);
});
