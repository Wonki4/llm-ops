import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/api.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { formatDetail } = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);

test("an error that lists items shows them after its message", () => {
  const detail = { code: "live_changes_unexpressible", message: "The deployment cannot express these changes", items: ["decode: --dtype", "main: command"] };
  assert.equal(formatDetail(detail), "The deployment cannot express these changes: decode: --dtype; main: command");
});

test("an error object without items shows its message alone", () => {
  assert.equal(formatDetail({ code: "live_changes", message: "Changed in the cluster", live_hash: "abc" }), "Changed in the cluster");
  assert.equal(formatDetail({ message: "Nothing listed", items: [] }), "Nothing listed");
});

test("a limit the server enforces names the field it is about", () => {
  const detail = [{
    type: "less_than_equal", loc: ["body", "probes", "startup", "failure_threshold"],
    msg: "Input should be less than or equal to 1000", input: 1001, ctx: { le: 1000 },
  }];
  assert.equal(formatDetail(detail), "probes.startup.failure_threshold: Input should be less than or equal to 1000");
});

test("several field errors each keep their own field", () => {
  const detail = [
    { type: "missing", loc: ["body", "image"], msg: "Field required" },
    { type: "int_parsing", loc: ["query", "limit"], msg: "Input should be a valid integer" },
    { type: "greater_than_equal", loc: ["body", "storages", 0, "size_gi"], msg: "Input should be greater than or equal to 1" },
  ];
  assert.equal(formatDetail(detail), [
    "image: Field required", "query.limit: Input should be a valid integer",
    "storages.0.size_gi: Input should be greater than or equal to 1",
  ].join("; "));
});

test("a message a validator wrote itself is shown as written", () => {
  const detail = [{ type: "value_error", loc: ["body", "probes", "liveness"], msg: "Value error, liveness/startup success_threshold must be 1" }];
  assert.equal(formatDetail(detail), "liveness/startup success_threshold must be 1");
});

test("an error about the whole request has no field to name", () => {
  assert.equal(formatDetail([{ type: "model_attributes_type", loc: ["body"], msg: "Input should be a valid dictionary" }]), "Input should be a valid dictionary");
  assert.equal(formatDetail(["plain text"]), "plain text");
});
