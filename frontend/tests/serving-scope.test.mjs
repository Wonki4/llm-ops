import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/serving-scope.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { scopeFromParams, scopeQuery, inScope, namespacesIn, recipeTarget } = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);
const settings = { default_namespace: "portal", clusters: [
  { id: "A", namespace: "a-serving", is_default: true },
  { id: "B", namespace: "b-serving", is_default: false },
] };

test("explicit non-default cluster uses its namespace and survives a link round trip", () => {
  const scope = scopeFromParams(new URLSearchParams("cluster=B"), settings);
  assert.deepEqual(scope, { cluster: "B", ns: "b-serving" });
  assert.deepEqual(scopeFromParams(new URLSearchParams(scopeQuery(scope, true)), settings), scope);
  assert.equal(inScope(scope, { cluster_id: "B", namespace: "b-serving" }), true);
  assert.equal(inScope(scope, { cluster_id: "A", namespace: "b-serving" }), false);
  assert.deepEqual(namespacesIn([{ cluster_id: "A", namespace: "a-serving" }, { cluster_id: "B", namespace: "b-serving" }], "B"), ["b-serving"]);
});
test("omitted scope chooses defaults while explicit all remains all", () => {
  assert.deepEqual(scopeFromParams(new URLSearchParams(), settings), { cluster: "A", ns: "a-serving" });
  assert.deepEqual(scopeFromParams(new URLSearchParams("cluster=&ns="), settings), { cluster: "", ns: "" });
});
test("a recipe is sized on its own default target until the address names a cluster", () => {
  const own = { cluster_id: "B", namespace: "research" };
  assert.deepEqual(recipeTarget(new URLSearchParams(), own), { cluster_id: "B", namespace: "research", chosen: false });
  assert.deepEqual(recipeTarget(new URLSearchParams("ns=mine"), own), { cluster_id: "B", namespace: "mine", chosen: false });
  assert.deepEqual(recipeTarget(new URLSearchParams("cluster=A"), own), { cluster_id: "A", namespace: null, chosen: true });
  assert.deepEqual(recipeTarget(new URLSearchParams("cluster=default&ns=+x+"), own), { cluster_id: null, namespace: "x", chosen: true });
  assert.deepEqual(recipeTarget(new URLSearchParams(), { cluster_id: null, namespace: null }), { cluster_id: null, namespace: null, chosen: false });
});
