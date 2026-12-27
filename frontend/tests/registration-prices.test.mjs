import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/registration-prices.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { draftOf, pricesOf } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const typed = (input, output, cache_read = "") => ({ input, output, cache_read });

test("the saved prices are shown, and a price that is not there is blank", () => {
  assert.deepEqual(draftOf({ input: 0.4, output: 1.2, cache_read: 0 }), typed("0.4", "1.2", "0"));
  assert.deepEqual(draftOf({ input: 0.4, output: 1.2, cache_read: null }), typed("0.4", "1.2"));
  assert.deepEqual(draftOf(null), typed("", ""));
});

test("nothing typed means no prices", () => {
  assert.equal(pricesOf(typed("", " ")), null);
});

test("cached input costs what input costs when its price is left out", () => {
  assert.deepEqual(pricesOf(typed("0.4", "1.2")), { input: 0.4, output: 1.2, cache_read: 0.4 });
  assert.deepEqual(pricesOf(typed("0.4", "1.2", "0")), { input: 0.4, output: 1.2, cache_read: 0 });
});

test("input and output come together, and no price is below 0", () => {
  for (const wrong of [typed("0.4", ""), typed("", "1.2"), typed("", "", "0.1"), typed("-1", "1"), typed("1", "1", "-1"), typed("x", "1")]) {
    assert.equal(pricesOf(wrong), undefined, JSON.stringify(wrong));
  }
});
