import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/deployment-effects.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { lostWith, stopsPods } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

test("what goes with a deployment is named before it is deleted", () => {
  assert.deepEqual(lostWith({ registration_state: "none" }), ["Pods"]);
  assert.deepEqual(lostWith({ registration_state: "registered", router_stack_created: true }), ["Pods", "Registration", "Router"]);
});

test("a registration that was only asked for is no registration, and a router of someone else stays", () => {
  assert.deepEqual(lostWith({ registration_state: "requested", router_stack_created: false }), ["Pods"]);
});

test("only going down to zero stops a deployment", () => {
  assert.equal(stopsPods(2, 0), true);
  for (const [from, to] of [[0, 0], [2, 1], [0, 1]]) assert.equal(stopsPods(from, to), false);
});
