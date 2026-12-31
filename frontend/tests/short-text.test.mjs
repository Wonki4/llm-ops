import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/short-text.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { shortImage } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

test("an image is shown by its name and tag, without the registry", () => {
  assert.equal(shortImage("registry.internal.corp/vllm/vllm-openai:v0.31.0"), "vllm-openai:v0.31.0");
  assert.equal(shortImage("localhost:5000/vllm"), "vllm");
  assert.equal(shortImage("mock-vllm:cpu"), "mock-vllm:cpu");
});

test("a digest is cut to its first letters, the tag stays", () => {
  const digest = "0123456789abcdef".repeat(4);
  assert.equal(shortImage(`ghcr.io/llm/vllm@sha256:${digest}`), "vllm@sha256:0123456789ab");
  assert.equal(shortImage(`ghcr.io/llm/vllm:v1@sha256:${digest}`), "vllm:v1@sha256:0123456789ab");
});

test("an image that is missing or ends in a slash is not turned into nothing", () => {
  assert.equal(shortImage(""), "");
  assert.equal(shortImage("registry/"), "registry/");
});
