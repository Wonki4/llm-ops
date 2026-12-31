import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/router-status.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { healthTone, routerTone, syncTone } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

test("a router that does not serve stands out from one that does", () => {
  assert.equal(healthTone("Healthy"), "good");
  assert.equal(healthTone("Degraded"), "bad");
  assert.equal(healthTone("Missing"), "bad");
});

test("a router on its way, or stopped on purpose, is worth a look and not a fault", () => {
  assert.equal(healthTone("Progressing"), "attention");
  assert.equal(healthTone("Suspended"), "attention");
  assert.equal(syncTone("OutOfSync"), "attention");
});

test("what is as usual, or not known, stays quiet", () => {
  assert.equal(syncTone("Synced"), "quiet");
  for (const status of ["Unknown", "", "SomethingNew"]) {
    assert.equal(healthTone(status), "quiet");
    assert.equal(syncTone(status), "quiet");
  }
});

test("the message of a router is as loud as the worst it says", () => {
  assert.equal(routerTone("Degraded", "Synced"), "bad");
  assert.equal(routerTone("Healthy", "OutOfSync"), "attention");
  assert.equal(routerTone("Healthy", "Synced"), "quiet");
});

test("a message of a router whose state could not be read is worth a look", () => {
  assert.equal(routerTone("Unknown", "Unknown"), "attention");
  assert.equal(routerTone("Healthy", "Unknown"), "attention");
});
