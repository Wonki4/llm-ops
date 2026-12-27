import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/registration-prices.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { draftOf, pricesOf, registrationPrices } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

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

test("a form that nobody touched keeps the saved prices, and fills in only the cache price that is not there", () => {
  const saved = (input, output, cache_read) => ({ input, output, cache_read });
  const keep = { prices: undefined, wrong: false };
  assert.deepEqual(registrationPrices(null, null), keep);
  assert.deepEqual(registrationPrices(null, saved(0.4, 1.2, 0.04)), keep);
  assert.deepEqual(registrationPrices(null, saved(0.4, 1.2, 0)), keep);
  assert.deepEqual(registrationPrices(null, saved(0.1, null, null)), keep, "an embedding model has no output price");
  assert.deepEqual(registrationPrices(null, saved(0.4, 1.2, null)), {
    prices: { input: 0.4, output: 1.2, cache_read: 0.4 }, wrong: false,
  });
});

test("what was typed is sent, also when it says no prices", () => {
  const saved = { input: 0.4, output: 1.2, cache_read: 0.04 };
  assert.deepEqual(registrationPrices(typed("", ""), saved), { prices: null, wrong: false });
  assert.deepEqual(registrationPrices(typed("1", ""), saved), { prices: undefined, wrong: true });
  assert.deepEqual(registrationPrices(typed("1", "2"), saved), {
    prices: { input: 1, output: 2, cache_read: 1 }, wrong: false,
  });
});
