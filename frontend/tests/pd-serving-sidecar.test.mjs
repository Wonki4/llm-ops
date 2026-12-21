import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

// pd-serving imports serving-engines at runtime; the sidecar default does not use it, so stub it.
const STUB = "data:text/javascript,export const accessLogFilterArgs=()=>[];export const engineArgsToFlags=()=>[];export const withCacheDetails=(a,b)=>b;";
const source = (await readFile(new URL("../src/lib/pd-serving.ts", import.meta.url), "utf8"))
  .replace('"@/lib/serving-engines"', JSON.stringify(STUB));
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const mod = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);

test("the default decode sidecar leaves args and image to the llm-d release", () => {
  const sidecar = mod.defaultSidecar({ sidecar_image: "legacy/sidecar:1" });
  assert.equal(sidecar.args ?? null, null);
  assert.ok(!("image" in sidecar));
  assert.deepEqual(sidecar.env, {});
  assert.deepEqual(sidecar.requests, {});
  assert.deepEqual(sidecar.limits, {});
});

test("the release's sidecar args are no longer mirrored in the frontend", () => {
  assert.equal("DEFAULT_SIDECAR_ARGS" in mod, false);
});
