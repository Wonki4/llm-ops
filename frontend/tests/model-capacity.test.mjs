import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

// The module uses two others. They are put in front of it, without their imports.
const read = (name) => readFile(new URL(`../src/lib/${name}.ts`, import.meta.url), "utf8");
const parts = await Promise.all(["model-budgets", "model-rate-limits", "model-capacity"].map(read));
const source = parts.map((x) => x.replace(/^import .*$/gm, "")).join("\n");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { about, badCells, barsOf, basisMessage, chartTop, draftOf, isSaved, limitsOf, nothingBecause, sameBasis, share, startOf, totalOf, whatIfPath, wholePercent } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const draft = (rpm, input_tpm = "", output_tpm = "") => ({ rpm, input_tpm, output_tpm });
const HOUR = 3_600_000;
const ONE = { aggregated: 1 };
const SET = { prefill: 3, decode: 2 };
const DEPLOYMENT = { id: "11111111-1111-1111-1111-111111111111", name: "glm-5", ready: { aggregated: 5 } };

test("the form starts from what is saved", () => {
  assert.deepEqual(draftOf({ rpm: 600, input_tpm: null, output_tpm: 307200 }), draft("600", "", "307,200"));
  assert.deepEqual(draftOf(null), draft(""));
});

test("a rate of nothing is not filled in, as a limit starts at one", () => {
  assert.deepEqual(draftOf({ rpm: 5, input_tpm: 10, output_tpm: 0 }), draft("5", "10", ""));
});

test("a rate that nobody knows leaves its cell empty", () => {
  assert.deepEqual(draftOf({ rpm: 200, input_tpm: null, output_tpm: 60000 }), draft("200", "", "60,000"));
});

test("a set of both pools is the same by its counts, in any order", () => {
  assert.equal(sameBasis(SET, { decode: 2, prefill: 3 }), true);
  assert.equal(sameBasis(SET, { prefill: 1, decode: 2 }), false);
  assert.equal(sameBasis(ONE, { aggregated: 1 }), true);
  assert.equal(sameBasis(ONE, SET), false);
  assert.equal(sameBasis(ONE, null), false);
  assert.equal(sameBasis(null, null), true);
});

test("the table says what its values are for", () => {
  assert.deepEqual([null, ONE, SET].map(basisMessage), [["wholeModel", {}], ["perReplica", {}], ["perSet", { prefill: 3, decode: 2 }]]);
});

test("a value for something else does not start the form", () => {
  const stored = { rpm: 1000, input_tpm: null, output_tpm: null, basis: null };
  assert.equal(startOf({ stored, basis: ONE }), null);
  assert.equal(startOf({ stored, basis: null }), stored);
  assert.equal(startOf({ stored: null, basis: ONE }), null);
});

test("the whole model takes the value of every running replica", () => {
  assert.deepEqual(totalOf({ rpm: 200, input_tpm: 40000, output_tpm: null }, 5), { rpm: 1000, input_tpm: 200000, output_tpm: null });
  // 4 of the 3 prefills of a set.
  assert.deepEqual(totalOf({ rpm: 200, input_tpm: 300, output_tpm: 1 }, 4 / 3), { rpm: 266, input_tpm: 400, output_tpm: 1 });
  assert.deepEqual(totalOf({ rpm: 10, input_tpm: null, output_tpm: null }, 0.7), { rpm: 7, input_tpm: null, output_tpm: null });
});

test("without a minute that can be used it says which of the reasons it is", () => {
  const found = { until: "2026-12-22T14:00:00Z", since: null, left_out: 0, without_replicas: 0 };
  assert.equal(nothingBecause({ ...found, until: null }), "noRecords");
  assert.equal(nothingBecause(found), "noRequests");
  assert.equal(nothingBecause({ ...found, left_out: 40 }), "replicasUnknown");
  assert.equal(nothingBecause({ ...found, left_out: 40, since: "2026-12-22T13:00:00Z" }), "replicasUnknownSince");
  // A stopped deployment that is still called: the number of replicas is known, and it is 0.
  assert.equal(nothingBecause({ ...found, without_replicas: 60 }), "noReplicas");
  assert.equal(nothingBecause({ ...found, without_replicas: 60, left_out: 1, since: "2026-12-22T13:00:00Z" }), "noReplicas");
});

test("a part of the input is never told as none or as all of it", () => {
  assert.deepEqual([0, 0.0004, 0.004, 0.876, 0.999, 1].map(wholePercent), [0, 0.01, 0.01, 0.88, 0.99, 1]);
});

test("numbers are read with commas and spaces, and empty is unlimited", () => {
  assert.deepEqual(limitsOf(draft("12,000", " 600 ")), { rpm: 12000, input_tpm: 600, output_tpm: null });
});

test("a cell that is no number is named, and there are no limits meanwhile", () => {
  assert.deepEqual(badCells(draft("abc", "0", "1.5")), ["rpm", "input_tpm", "output_tpm"]);
  assert.deepEqual(badCells(draft("1", "", "-2")), ["output_tpm"]);
  assert.equal(limitsOf(draft("1", "", "-2")), null);
});

test("there is something to save while another name on the server has other values", () => {
  const stored = { rpm: 600, input_tpm: null, output_tpm: null, first_token: 5, everywhere: true, basis: null, deployment_id: null };
  const limits = limitsOf(draft("600"));
  assert.equal(isSaved(limits, 5, stored, null, null), true);
  assert.equal(isSaved(limits, 5, { ...stored, everywhere: false }, null, null), false);
  assert.equal(isSaved(limits, 10, stored, null, null), false);
  assert.equal(isSaved(limitsOf(draft("601")), 5, stored, null, null), false);
  assert.equal(isSaved(limitsOf(draft("")), 10, null, null, null), true);
  assert.equal(isSaved(limitsOf(draft("1")), 5, null, null, null), false);
});

test("there is something to save while the same value is for something else or from another deployment", () => {
  const stored = { rpm: 200, input_tpm: null, output_tpm: null, first_token: 5, everywhere: true, basis: ONE, deployment_id: DEPLOYMENT.id };
  const limits = limitsOf(draft("200"));
  assert.equal(isSaved(limits, 5, stored, ONE, DEPLOYMENT.id), true);
  assert.equal(isSaved(limits, 5, stored, ONE, "another"), false);
  assert.equal(isSaved(limits, 5, stored, null, null), false);
  assert.equal(isSaved(limits, 5, stored, SET, DEPLOYMENT.id), false);
});

test("the question names every model and only the values there are", () => {
  const found = { names: ["org/a", "b c"], basis: null, deployment: null };
  const path = whatIfPath(found, 14, 5, { rpm: 600, input_tpm: null, output_tpm: 170000 });
  assert.equal(path, "/api/admin/model-capacity/what-if?name=org%2Fa&name=b+c&days=14&first_token=5&rpm=600&output_tpm=170000");
});

test("the question names the deployment and what the values are for, where there is one", () => {
  const path = whatIfPath({ names: ["a"], basis: ONE, deployment: DEPLOYMENT }, 14, 5, { rpm: 200, input_tpm: null, output_tpm: null });
  const asked = new URL(path, "http://portal").searchParams;
  assert.equal(asked.get("deployment"), DEPLOYMENT.id);
  assert.equal(asked.get("basis"), '{"aggregated":1}');
});

test("without a value there is nothing to ask", () => {
  const found = { names: ["a"], basis: null, deployment: null };
  assert.equal(whatIfPath(found, 14, 5, limitsOf(draft(""))), null);
  assert.equal(whatIfPath(found, 14, 5, limitsOf(draft("600", "abc"))), null);
});

test("a bar stands at its hour and is an hour wide", () => {
  const start = Date.parse("2026-12-22T00:00:00Z");
  const hours = [
    { at: "2026-12-22T00:00:00+00:00", rpm: 5, input_tpm: 500, output_tpm: 50, slow: false },
    { at: "2026-12-22T06:00:00+00:00", rpm: 9, input_tpm: 900, output_tpm: 90, slow: true },
    { at: "2026-12-22T09:00:00+00:00", rpm: 1, input_tpm: 100, output_tpm: 10, slow: null },
  ];
  assert.deepEqual(barsOf(hours, "input_tpm", start, start + 12 * HOUR), [
    { at: start, x: 0, width: 1 / 12, value: 500, slow: false },
    { at: start + 6 * HOUR, x: 0.5, width: 1 / 12, value: 900, slow: true },
    { at: start + 9 * HOUR, x: 0.75, width: 1 / 12, value: 100, slow: null },
  ]);
});

test("the top of the chart is a round number above the bars and the limit", () => {
  const tops = [[[619], null], [[3_599_240], null], [[100, 120], null], [[100], 600], [[1000], 5], [[], null], [[0], null]];
  assert.deepEqual(tops.map(([values, limit]) => chartTop(values.map((value) => ({ value })), limit)), [1000, 5_000_000, 200, 1000, 1000, 1, 1]);
});

test("an estimate is told in two digits, and a small count as it is", () => {
  assert.deepEqual([0, 7, 99, 104, 41_234, 1_250_000].map(about), [0, 7, 99, 100, 41_000, 1_300_000]);
});

test("a share never reads as none when there is some, nor as all when some is left", () => {
  assert.deepEqual([[0, 10], [1, 100_000], [11, 1000], [999_999, 1_000_000], [5, 5], [0, 0]].map((x) => share(...x)), [0, 0.001, 0.011, 0.999, 1, 0]);
});
