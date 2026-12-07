import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/live-changes.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { diffRows, flagText } = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);

test("diff rows read in a fixed order with flags as typed", () => {
  assert.deepEqual(diffRows({
    image: { portal: "vllm:v1", cluster: "vllm:v2" },
    added: { "enforce-eager": [null] },
    removed: { "max-model-len": ["8192"] },
    changed: { "max-num-seqs": { portal: ["64"], cluster: ["128"] } },
    others: { portal: ["-tp", "2"], cluster: ["-tp", "4"] },
  }), [
    { kind: "image", label: "image", portal: "vllm:v1", cluster: "vllm:v2" },
    { kind: "changed", label: "--max-num-seqs", portal: "--max-num-seqs 64", cluster: "--max-num-seqs 128" },
    { kind: "added", label: "--enforce-eager", portal: "", cluster: "--enforce-eager" },
    { kind: "removed", label: "--max-model-len", portal: "--max-model-len 8192", cluster: "" },
    { kind: "others", label: "others", portal: "-tp 2", cluster: "-tp 4" },
  ]);
});

test("repeated flags keep every occurrence", () => {
  assert.equal(flagText("x", ["1", "2"]), "--x 1 --x 2");
  assert.equal(flagText("x", [null]), "--x");
});

test("keys read in order within a kind and a missing command side is blank", () => {
  assert.deepEqual(diffRows({
    command: { portal: null, cluster: ["python3", "-m", "vllm"] },
    added: { zeta: ["1"], alpha: ["2"] },
  }), [
    { kind: "command", label: "command", portal: "", cluster: "python3 -m vllm" },
    { kind: "added", label: "--alpha", portal: "", cluster: "--alpha 2" },
    { kind: "added", label: "--zeta", portal: "", cluster: "--zeta 1" },
  ]);
});
