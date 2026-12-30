import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/model-rows.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { countModels, notCallable, pageOf, usableFirst } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const row = (name, callable) => ({ name, model: { model_name: name, callable } });
const HIDDEN = { name: "hidden", model: null };

test("only what the server is sure about counts as not callable", () => {
  assert.equal(notCallable(row("soon", false)), true);
  // LiteLLM did not answer, an older server says nothing, and a hidden model may well be served.
  for (const unsure of [row("a", true), row("a", null), row("a", undefined), HIDDEN]) assert.equal(notCallable(unsure), false);
});

test("models that cannot be called yet are not counted with the others", () => {
  assert.deepEqual(countModels([row("a", true), row("soon", false), row("b", null), HIDDEN]), { usable: 3, notYet: 1 });
  assert.deepEqual(countModels([]), { usable: 0, notYet: 0 });
});

test("they stand last, and the order stays as it was otherwise", () => {
  const rows = [row("soon", false), row("b", true), row("later", false), row("a", true)];
  assert.deepEqual(usableFirst(rows).map((x) => x.name), ["b", "a", "soon", "later"]);
  assert.equal(rows[0].name, "soon");
});

test("a page of a long list, and the last one where there are not so many", () => {
  const list = Array.from({ length: 120 }, (_, i) => i);
  assert.deepEqual(pageOf(list, 1, 50), { page: 1, items: list.slice(0, 50) });
  assert.deepEqual(pageOf(list, 3, 50), { page: 3, items: list.slice(100) });
  assert.deepEqual(pageOf(list, 9, 50), { page: 3, items: list.slice(100) });
  for (const wrong of [0, -2, 1.5, NaN]) assert.equal(pageOf(list, wrong, 50).page, 1);
  assert.deepEqual(pageOf([], 4, 50), { page: 1, items: [] });
});
