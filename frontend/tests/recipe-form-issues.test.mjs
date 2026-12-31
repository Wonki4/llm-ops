import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const compile = async (name, replace = (js) => js) => {
  const source = await readFile(new URL(`../src/lib/${name}.ts`, import.meta.url), "utf8");
  const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
  return `data:text/javascript;base64,${Buffer.from(replace(js)).toString("base64")}`;
};
const engines = await compile("serving-engines");
const { recipeIssues, kvExtraOf } = await import(
  await compile("recipe-form-issues", (js) => js.replace('"@/lib/serving-engines"', JSON.stringify(engines)))
);

const POOL = { image: "vllm/vllm-openai:latest", model_path: "org/model", engine_args: null, vllm_extra_args: null };
const single = (patch = {}) => ({ name: "glm", engine: "vllm", serving_mode: "aggregated", pd_config: null, ...POOL, ...patch });
const split = (pd, patch = {}) => ({ ...single(patch), serving_mode: "pd", pd_config: pd });
const ids = (issues) => issues.map((i) => i.id);
const save = { requireName: true };

test("a filled recipe has nothing to fix", () => {
  assert.deepEqual(recipeIssues(single(), "", [], save), []);
  assert.deepEqual(recipeIssues(split({ prefill: POOL, decode: POOL }), "", [], save), []);
});

test("every empty field is named at once, in the order of the screen", () => {
  const blank = single({ name: "", image: "", model_path: "", engine_args: { "enable-auto-tool-choice": true } });
  assert.deepEqual(recipeIssues(blank, "", [], save), [
    { id: "recipe-name", message: "nameMissing" },
    { id: "recipe-image", message: "imageMissing" },
    { id: "recipe-model-path", message: "modelPathMissing" },
    { id: "recipe-arg-tool-call-parser", message: "toolParserRequired" },
  ]);
});

test("only the field that is empty is named, and spaces are empty", () => {
  assert.deepEqual(ids(recipeIssues(single({ image: "  " }), "", [], save)), ["recipe-image"]);
  assert.deepEqual(ids(recipeIssues(single({ name: " " }), "", [], save)), ["recipe-name"]);
});

test("a preview does not need the name", () => {
  assert.deepEqual(recipeIssues(single({ name: "" }), "", [], { requireName: false }), []);
});

test("SGLang has no parser field to fill", () => {
  assert.deepEqual(recipeIssues(single({ engine: "sglang", engine_args: { "enable-auto-tool-choice": true } }), "", [], save), []);
});

test("each pool of a split recipe answers for its own fields, not the recipe row", () => {
  const pd = { prefill: { ...POOL, image: "" }, decode: { ...POOL, model_path: null, engine_args: { "enable-auto-tool-choice": true } } };
  assert.deepEqual(ids(recipeIssues(split(pd, { image: "", model_path: "" }), "", [], save)),
    ["pd-prefill-image", "pd-decode-model-path", "pd-decode-arg-tool-call-parser"]);
  assert.deepEqual(ids(recipeIssues(split(null), "", [], save)),
    ["pd-prefill-image", "pd-prefill-model-path", "pd-decode-image", "pd-decode-model-path"]);
});

test("router inputs are named by their own field and keep their own text", () => {
  const router = [{ feature: "prefix_cache", field: "weight", reason: "min" }];
  assert.deepEqual(recipeIssues(single({ image: "" }), "", router, save), [
    { id: "recipe-image", message: "imageMissing" },
    { id: "router-input-prefix_cache-weight", message: "routerInputInvalid" },
  ]);
});

test("the shared KV text has to be a JSON object while its field is on the screen", () => {
  const pd = { prefill: POOL, decode: POOL };
  for (const text of ["{", "[1]", "3", "null"]) {
    assert.deepEqual(recipeIssues(split(pd), text, [], save), [{ id: "pd-kv-extra", message: "pdKvExtraInvalid" }], text);
  }
  assert.deepEqual(recipeIssues(split(pd), '{"a": 1}', [], save), []);
  assert.deepEqual(recipeIssues(split(pd), "  ", [], save), []);
  // An aggregated recipe has no such field, and pools with their own settings hide it.
  assert.deepEqual(recipeIssues(single(), "{", [], save), []);
  const own = { prefill: { ...POOL, pd_extras: {} }, decode: { ...POOL, pd_extras: {} } };
  assert.deepEqual(recipeIssues(split(own), "{", [], save), []);
});

test("KV text reads as an object, nothing when empty, null when it is not one", () => {
  assert.deepEqual(kvExtraOf('{"a": 1}'), { a: 1 });
  assert.deepEqual(kvExtraOf(" "), {});
  assert.equal(kvExtraOf("[1]"), null);
  assert.equal(kvExtraOf("{"), null);
});
