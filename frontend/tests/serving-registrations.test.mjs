import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/serving-registrations.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { unregisteredDeployments, pendingNote, orphanRows } = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);

const dep = (over = {}) => ({
  id: "d1", model_name: "glm", litellm_model_name: null, namespace: "llm", cluster_id: null,
  status: "Ready", validation_state: null, registration_state: "none", ...over,
});

test("unregistered deployments leave out registered ones and validation attempts", () => {
  const rows = [
    dep(), dep({ id: "d2", registration_state: "requested" }), dep({ id: "d3", registration_state: "registered" }),
    dep({ id: "d4", validation_state: "candidate" }), dep({ id: "d5", validation_state: "published" }),
  ];
  assert.deepEqual(unregisteredDeployments(rows).map(d => d.id), ["d1", "d2", "d5"]);
});

test("a request says whether it waits for Ready or is being retried", () => {
  assert.equal(pendingNote(dep()), null);
  assert.equal(pendingNote(dep({ registration_state: "requested", status: "Pending" })), "requestedWaiting");
  assert.equal(pendingNote(dep({ registration_state: "requested" })), "requestedRetrying");
});

test("registrations without a serving: missing portal deployments, then external records as reported", () => {
  const deps = [
    dep({ registration_state: "registered", status: "Missing", litellm_model_name: "zai/glm" }),
    dep({ id: "d2", registration_state: "registered" }),
    dep({ id: "d3", registration_state: "requested", status: "Missing" }),
  ];
  const record = (id, model_name) => ({ id, model_name, api_base: "https://a", litellm_model_id: `m-${id}` });
  const orphans = [
    { registration: record("r1", "llama"), cluster_id: null, cluster_name: "default", namespace: "llm",
      deployment_name: "gone-vllm", state: "not_found" },
    { registration: record("r2", "qwen"), cluster_id: "c1", cluster_name: "prod", namespace: "team-a",
      deployment_name: "qwen-vllm", state: "unknown" },
  ];
  assert.deepEqual(orphanRows(deps, orphans), [
    { kind: "deployment", id: "d1", callName: "zai/glm", servingName: "glm", cluster: "default", namespace: "llm", state: "missing" },
    { kind: "external", id: "r1", callName: "llama", servingName: "gone-vllm", cluster: "default", namespace: "llm", state: "not_found" },
    { kind: "external", id: "r2", callName: "qwen", servingName: "qwen-vllm", cluster: "prod", namespace: "team-a", state: "unknown" },
  ]);
});
