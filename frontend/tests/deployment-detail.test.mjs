import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/deployment-detail.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { deploymentProblems, otherRouters, routerFault } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const plain = {
  serving_mode: "aggregated", status: "Ready", status_message: null, validation_state: null,
  live_changes: null, storage_stale: [], router_apply_error: null, router_stack: null, router_stack_id: null, pd_status: null,
};
const router = { id: "own", name: "own", namespace: "default", ingress_host: "a.local", created_by_deployment: true, status_message: null };
const kinds = (dep) => deploymentProblems({ ...plain, ...dep }).map((problem) => problem.kind);

test("a deployment that runs as it should has no problems", () => {
  assert.deepEqual(kinds({}), []);
  assert.deepEqual(kinds({ serving_mode: "pd", router_stack: router }), []);
});

test("one that was stopped on purpose is no problem, whatever its status says", () => {
  assert.deepEqual(kinds({ status: "Stopped", status_message: "replicas set to 0" }), []);
});

test("every problem is told once, the state of the pods first", () => {
  assert.deepEqual(kinds({
    status: "Pending", status_message: "No ready pods yet", live_changes: { pools: {} }, storage_stale: ["s1"], router_apply_error: "forbidden",
  }), ["status", "router", "live", "storage"]);
});

test("waiting for the router takes the place of the same words in the status", () => {
  const waiting = {
    serving_mode: "pd", router_stack: router, status_message: "Serving ready; waiting for the router: not Healthy",
    pd_status: { router: { ready: false, reason: "not Healthy" } },
  };
  assert.deepEqual(deploymentProblems({ ...plain, ...waiting }), [{ kind: "routerWaiting", message: "not Healthy" }]);
});

test("split pools need a router, but a validation candidate is never registered", () => {
  assert.deepEqual(kinds({ serving_mode: "pd" }), ["noRouter"]);
  assert.deepEqual(kinds({ serving_mode: "pd", validation_state: "candidate" }), []);
});

test("what stopped the portal from applying a router comes before what Argo CD says of it", () => {
  const said = { ...router, status_message: "ComparisonError" };
  assert.equal(routerFault({ router_apply_error: "forbidden", router_stack: said }), "forbidden");
  assert.equal(routerFault({ router_apply_error: null, router_stack: said }), "ComparisonError");
  assert.equal(routerFault({ router_apply_error: null, router_stack: null }), null);
});

test("the deployment's own router is not one of the others", () => {
  const stacks = [{ id: "own", name: "own", selector: {} }, { id: "shared", name: "shared", selector: {} }];
  assert.deepEqual(otherRouters({ router_stack_id: "own", llmd_stacks: stacks }).map((stack) => stack.id), ["shared"]);
  assert.deepEqual(otherRouters({ router_stack_id: null, llmd_stacks: stacks }).map((stack) => stack.id), ["own", "shared"]);
  assert.deepEqual(otherRouters({ router_stack_id: null }), []);
});
