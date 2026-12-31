import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/leave-guard.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { leavesPage, opensHere, sameValue } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const HERE = "https://portal.example/admin/recipes/r1?tab=edit";

test("another page or another tab of the same page leaves the form", () => {
  assert.equal(leavesPage("https://portal.example/admin/deployments", HERE), true);
  assert.equal(leavesPage("https://portal.example/admin/recipes/r1?tab=capacity", HERE), true);
  assert.equal(leavesPage("https://elsewhere.example/", HERE), true);
});

test("the same address, a place on it and a mail address do not", () => {
  assert.equal(leavesPage(HERE, HERE), false);
  assert.equal(leavesPage(`${HERE}#router`, HERE), false);
  assert.equal(leavesPage("mailto:someone@example.com", HERE), false);
  assert.equal(leavesPage("", HERE), false);
});

test("a click that opens somewhere else keeps the form", () => {
  const click = { button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false };
  const link = { target: "", download: "" };
  assert.equal(opensHere(click, link), true);
  assert.equal(opensHere(click, { ...link, target: "_self" }), true);
  assert.equal(opensHere(click, { ...link, target: "_blank" }), false);
  assert.equal(opensHere(click, { ...link, download: "values.yaml" }), false);
  assert.equal(opensHere({ ...click, button: 1 }, link), false);
  for (const key of ["metaKey", "ctrlKey", "shiftKey", "altKey"]) assert.equal(opensHere({ ...click, [key]: true }, link), false, key);
});

test("typing and taking it back is no change", () => {
  const before = { name: "glm", description: null, engine_args: { a: 1, b: true }, tags: ["x", "y"] };
  assert.equal(sameValue(before, structuredClone(before)), true);
  assert.equal(sameValue(before, { ...before, engine_args: { b: true, a: 1 } }), true, "the order of keys");
  assert.equal(sameValue(before, { name: "glm", engine_args: { a: 1, b: true }, tags: ["x", "y"] }), true, "null and not there");
});

test("anything typed, switched, added or moved is a change", () => {
  const before = { name: "glm", probes: { startup: {} }, tags: ["x", "y"], n: 0 };
  assert.equal(sameValue(before, { ...before, name: "glm " }), false);
  assert.equal(sameValue(before, { ...before, probes: { startup: null } }), false, "a probe switched off");
  assert.equal(sameValue(before, { ...before, tags: ["y", "x"] }), false);
  assert.equal(sameValue(before, { ...before, tags: ["x", "y", "z"] }), false);
  assert.equal(sameValue(before, { ...before, n: false }), false);
  assert.equal(sameValue(before, { ...before, extra: "new" }), false);
  assert.equal(sameValue({ a: [] }, { a: {} }), false);
});
