import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

// The module uses two others. They are put in front of it, without their imports.
const read = (name) => readFile(new URL(`../src/lib/${name}.ts`, import.meta.url), "utf8");
const parts = await Promise.all(["model-budgets", "model-rate-limits", "model-capacity"].map(read));
const source = parts.map((x) => x.replace(/^import .*$/gm, "")).join("\n");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { about, badCells, barsOf, chartTop, draftOf, isSaved, limitsOf, share, whatIfPath } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const draft = (rpm, input_tpm = "", output_tpm = "") => ({ rpm, input_tpm, output_tpm });
const HOUR = 3_600_000;

test("the form starts from what is saved", () => {
  assert.deepEqual(draftOf({ rpm: 600, input_tpm: null, output_tpm: 307200 }), draft("600", "", "307,200"));
  assert.deepEqual(draftOf(null), draft(""));
});

test("a rate of nothing is not filled in, as a limit starts at one", () => {
  assert.deepEqual(draftOf({ rpm: 5, input_tpm: 10, output_tpm: 0 }), draft("5", "10", ""));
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
  const stored = { rpm: 600, input_tpm: null, output_tpm: null, first_token: 5, everywhere: true };
  const limits = limitsOf(draft("600"));
  assert.equal(isSaved(limits, 5, stored), true);
  assert.equal(isSaved(limits, 5, { ...stored, everywhere: false }), false);
  assert.equal(isSaved(limits, 10, stored), false);
  assert.equal(isSaved(limitsOf(draft("601")), 5, stored), false);
  assert.equal(isSaved(limitsOf(draft("")), 10, null), true);
  assert.equal(isSaved(limitsOf(draft("1")), 5, null), false);
});

test("the question names every model and only the values there are", () => {
  const path = whatIfPath(["org/a", "b c"], 14, 5, { rpm: 600, input_tpm: null, output_tpm: 170000 });
  assert.equal(path, "/api/admin/model-capacity/what-if?name=org%2Fa&name=b+c&days=14&first_token=5&rpm=600&output_tpm=170000");
});

test("without a value there is nothing to ask", () => {
  assert.equal(whatIfPath(["a"], 14, 5, limitsOf(draft(""))), null);
  assert.equal(whatIfPath(["a"], 14, 5, limitsOf(draft("600", "abc"))), null);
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
