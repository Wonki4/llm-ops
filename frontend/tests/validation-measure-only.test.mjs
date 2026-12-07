import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

async function moduleUrl(path) {
  const source = await readFile(new URL(path, import.meta.url), "utf8");
  const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
  return `data:text/javascript;base64,${Buffer.from(js).toString("base64")}`;
}

const { publication, publishesWinner } = await import(await moduleUrl("../src/lib/recipe-validation.ts"));

test("a validation that publishes sends the host it will expose", () => {
  assert.deepEqual(publication(true, "model.internal.example.com"), { publish: true, ingress_host: "model.internal.example.com" });
});

test("a measure-only validation sends no host, even one typed before the choice changed", () => {
  assert.deepEqual(publication(false, "model.internal.example.com"), { publish: false, ingress_host: null });
});

test("a job saved before the choice existed published its winner", () => {
  assert.equal(publishesWinner({}), true);
  assert.equal(publishesWinner({ publish: true }), true);
  assert.equal(publishesWinner({ publish: false }), false);
});
