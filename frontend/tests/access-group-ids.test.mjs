import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/access-group-ids.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { removalOf } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const row = (input, status, keeps_access = null) => ({ input, user_id: status === "invalid" ? null : input.toUpperCase(), status, keeps_access });

test("a pasted list is sorted by what happens to each", () => {
  const rows = [row("emp1", "removed", true), row("EMP2", "removed", false), row("EMP3", "not_member"), row("홍길동", "invalid"), row("EMP4", "error"), row("EMP5", "removed", false)];
  assert.deepEqual(removalOf(rows), { going: ["EMP1", "EMP2", "EMP5"], withoutAccess: 2, notMember: ["EMP3"], invalid: ["홍길동"], failed: ["EMP4"] });
});

test("an empty list takes nobody out", () => {
  assert.deepEqual(removalOf([]), { going: [], withoutAccess: 0, notMember: [], invalid: [], failed: [] });
});
