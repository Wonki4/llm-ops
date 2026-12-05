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
