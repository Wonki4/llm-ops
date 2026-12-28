import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/people-limits.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { fullness, peopleAsked, percentOf, withPeopleAsked } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);
const asked = (address) => peopleAsked(new URLSearchParams(address));

test("an address without anything asks for everyone", () => {
  assert.deepEqual(asked("tab=limits"), { state: "", group: "", search: "", page: 1 });
});

test("an address nobody could have made here asks for what can be read of it", () => {
  assert.deepEqual(asked("state=blocked&page=-3&q=%20kim%20"), { state: "", group: "", search: "kim", page: 1 });
  assert.equal(asked("page=1.5").page, 1);
});

test("what is asked for is found again in the address", () => {
  const all = { state: "near", group: "연구 & 개발", search: "김 사원", page: 3 };
  assert.deepEqual(asked(withPeopleAsked("tab=limits&for=user", all)), all);
});

test("the rest of the address stays, and what is empty is left out", () => {
  assert.equal(withPeopleAsked("tab=limits&state=near&page=4", { state: "" }), "tab=limits");
  assert.equal(withPeopleAsked("for=user&group=dev&page=2", { page: 3 }), "for=user&group=dev&page=3");
});

test("another list starts on its first page", () => {
  assert.equal(withPeopleAsked("state=near&page=7", { group: "dev" }), "state=near&group=dev");
  assert.equal(withPeopleAsked("state=near&page=7", { search: "kim" }), "state=near&q=kim");
});

test("a budget that is not used up never says 100%", () => {
  assert.deepEqual([0, 0.799, 0.8, 0.29, 0.99999, 1, 1.234].map(percentOf), [0, 79, 80, 29, 99, 100, 123]);
  assert.deepEqual([null, 0.7999, 0.8, 0.99999, 1, 5].map(fullness), [null, null, "near", "near", "used_up", "used_up"]);
});
