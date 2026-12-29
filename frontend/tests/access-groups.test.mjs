import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/access-groups.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { buildAccessGroupIndex, mayCall } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const model = (model_name, ...access_groups) => ({ model_name, litellm_info: { model_info: { access_groups } } });
const models = [model("glm-5", "large"), model("qwen3-coder"), model("bge-m3")];
const index = buildAccessGroupIndex(models);
const byName = new Map(models.map((m) => [m.model_name, m]));
const callable = (key, team) => models.map((m) => m.model_name).filter((name) => mayCall(name, key, team, index, byName));
const all = ["glm-5", "qwen3-coder", "bge-m3"];

test("a key without models of its own can call what its team can", () => {
  assert.deepEqual(callable([], { models: ["qwen3-coder"] }), ["qwen3-coder"]);
  assert.deepEqual(callable(["all-team-models"], { models: ["large"] }), ["glm-5"]);
  assert.deepEqual(callable([], { models: [] }), all);
  assert.deepEqual(callable([], undefined), all, "nothing known about a team");
});

test("a key's own models narrow the team's, by name or by access group", () => {
  assert.deepEqual(callable(["large", "bge-m3"], { models: [] }), ["glm-5", "bge-m3"]);
  assert.deepEqual(callable(["large", "bge-m3"], { models: ["bge-m3"] }), ["bge-m3"]);
  assert.deepEqual(callable(["no-default-models"], { models: [] }), []);
});

test("a team's unified access groups add models, and an empty group adds none", () => {
  const group = (...names) => ({ access_group_id: "1", access_group_name: "g", models: names });
  assert.deepEqual(callable([], { models: ["bge-m3"], unified_access_groups: [group("large")] }), ["glm-5", "bge-m3"]);
  assert.deepEqual(callable([], { models: ["bge-m3"], unified_access_groups: [group()] }), ["bge-m3"]);
  assert.deepEqual(callable([], { models: ["bge-m3"], unified_access_groups: [group("all-proxy-models")] }), all);
});

test("a grant the portal cannot resolve hides nothing", () => {
  assert.deepEqual(callable(["openai/*"], { models: [] }), all);
});
