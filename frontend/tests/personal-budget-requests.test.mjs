import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

// The module uses others. They are put in front of it, without their imports and exports.
const read = (name) => readFile(new URL(`../src/lib/${name}.ts`, import.meta.url), "utf8");
const parts = await Promise.all(["budget-periods", "model-rate-limits", "model-budgets", "personal-budget-requests"].map(read));
const source = parts.map((x) => x.replace(/^import .*$/gm, "")).join("\n");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { amountOf, changedPeriod, leastOf, requestsAsked, waitingOf, withRequestsAsked } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

test("an amount has to be more than the budget now, and at most what may be asked for", () => {
  const bounds = { least: 10, most: 50 };
  assert.deepEqual(amountOf("20", bounds), { amount: 20, problem: null });
  assert.deepEqual(amountOf("$1,000.50", { least: 10, most: null }), { amount: 1000.5, problem: null });
  assert.deepEqual(amountOf("50", bounds), { amount: 50, problem: null });
  assert.deepEqual(amountOf("50.01", bounds), { amount: null, problem: "tooMuch" });
  assert.deepEqual(amountOf("10", bounds), { amount: null, problem: "tooLittle" });
  assert.deepEqual(amountOf("0", { least: null, most: null }), { amount: null, problem: "number" });
  assert.deepEqual(amountOf("abc", bounds), { amount: null, problem: "number" });
  assert.deepEqual(amountOf("12.345", bounds), { amount: null, problem: "number" });
});

test("nothing typed is no mistake, but no amount either", () => {
  assert.deepEqual(amountOf("  ", { least: 10, most: null }), { amount: null, problem: null });
});

test("while a budget is raised, a value for good is compared by the server: it alone knows what applies afterwards", () => {
  assert.equal(leastOf({ budget: 10, raised_until: null }, false), 10);
  assert.equal(leastOf({ budget: 10, raised_until: null }, true), 10);
  assert.equal(leastOf({ budget: 20, raised_until: "2027-01-01" }, true), 20);
  assert.equal(leastOf({ budget: 20, raised_until: "2027-01-01" }, false), null);
  assert.equal(leastOf(null, true), null);
});

test("an amount asked for a month is none for a day", () => {
  const of = (period, now) => changedPeriod({ status: "pending", period, now });
  assert.equal(of("1mo", { period: "1mo", source: "default" }), null);
  assert.equal(of("1mo", { period: "1d", source: "group" }), "1d");
  assert.equal(of("1mo", { period: null, source: "own" }), null);
  assert.equal(of("1mo", { period: "1d", source: "litellm" }), null, "the old budget is not what is asked about");
  assert.equal(of("1mo", null), null);
});

test("only a request that still waits stands in place of the button", () => {
  const of = (id, status) => ({ id, status });
  assert.equal(waitingOf([of("a", "expired"), of("b", "approved")]), undefined);
  assert.equal(waitingOf([of("a", "expired"), of("b", "pending")]).id, "b");
  assert.equal(waitingOf(undefined), undefined);
});

test("what the list is asked for stands in the address, and the rest of the address stays", () => {
  assert.deepEqual(requestsAsked(new URLSearchParams("type=personal&status=expired&q=kim&page=3")), { status: "expired", search: "kim", page: 3 });
  assert.deepEqual(requestsAsked(new URLSearchParams("status=all&page=x")), { status: "", search: "", page: 1 });
  assert.equal(withRequestsAsked("type=personal&page=3", { status: "pending" }), "type=personal&status=pending");
  assert.equal(withRequestsAsked("type=personal&status=pending", { page: 2 }), "type=personal&status=pending&page=2");
  assert.equal(withRequestsAsked("type=personal&status=pending&q=a", { status: "", search: "" }), "type=personal&status=all");
  assert.equal(withRequestsAsked("type=personal&status=all", { page: 2 }), "type=personal&status=all&page=2");
});

test("the list starts with the requests that wait for an answer", () => {
  assert.equal(requestsAsked(new URLSearchParams("type=personal")).status, "pending");
  assert.equal(requestsAsked(new URLSearchParams("status=nonsense")).status, "pending");
});
