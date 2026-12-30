import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/deploy-form.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { holdOf, toFix } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const FILLED = { releaseId: "r1", modelName: "glm", namespaceInvalid: false, gpuTypeMissing: false, ingressHost: "glm.example.com" };
const READY = { featuresMissing: false, storageBlocked: false, previewFailed: false, checking: false };

test("everything that keeps the form from being sent is named, in the order of the form", () => {
  assert.deepEqual(toFix(FILLED), []);
  assert.deepEqual(toFix({ releaseId: null, modelName: "", namespaceInvalid: true, gpuTypeMissing: true, ingressHost: "" }),
    ["release", "model", "namespace", "gpu", "host"]);
});

test("spaces are no name and no host", () => {
  assert.deepEqual(toFix({ ...FILLED, modelName: "  ", ingressHost: " " }), ["model", "host"]);
});

test("a filled form that has to wait says why, the cause before what follows from it", () => {
  assert.equal(holdOf(READY), null);
  assert.equal(holdOf({ ...READY, checking: true }), "checking");
  assert.equal(holdOf({ ...READY, previewFailed: true }), "preview");
  assert.equal(holdOf({ ...READY, storageBlocked: true, previewFailed: true }), "storage");
  assert.equal(holdOf({ featuresMissing: true, storageBlocked: true, previewFailed: true, checking: true }), "features");
});
