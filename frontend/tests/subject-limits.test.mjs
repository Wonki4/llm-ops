import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

// The module uses two others. They are put in front of it, without their imports and exports.
const read = (name) => readFile(new URL(`../src/lib/${name}.ts`, import.meta.url), "utf8");
const parts = await Promise.all(["model-rate-limits", "model-budgets", "subject-limits"].map(read));
const source = parts.map((x) => x.replace(/^import .*$/gm, "")).join("\n");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { badCells, besideTotal, blockedUntilReset: blocks, canGiveUp, changesOf, settingsOf, startEdit } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const row = (model, more) => ({
  model, usable: true, priced: true, spent: 0,
  budget: null, own_budget: false, other_budget: null,
  tpm: null, rpm: null, own_rate: false, other_tpm: null, other_rpm: null,
  litellm: null, ...more,
});
const rows = [
  row("*", { budget: 50, own_budget: true, other_budget: 30, tpm: 1000, rpm: 10, litellm: { budget: 50, spent: 45, state: "same" } }),
  row("A", { budget: 20, other_budget: 20 }),
  row("B", { tpm: 1200, rpm: null, own_rate: true }),
];
const typing = (rows, model, part) => {
  const { values } = startEdit(rows);
  return { rows, values: { ...values, [model]: { ...values[model], ...part } } };
};
const edit = (model, part) => typing(rows, model, part);

test("nothing typed is nothing to save", () => {
  assert.deepEqual(changesOf(startEdit(rows)), []);
  assert.deepEqual(changesOf(edit("*", { budget: " $50.00 ", tpm: "1,000" })), []);
});

test("only the changed row is sent, and the budget apart from TPM and RPM", () => {
  assert.deepEqual(changesOf(edit("A", { budget: "35.5" })), [{ model: "A", budget: 35.5 }]);
  assert.deepEqual(changesOf(edit("A", { budget: "" })), [{ model: "A", budget: null }]);
  assert.deepEqual(changesOf(edit("A", { budget: "0" })), [{ model: "A", budget: 0 }]);
});

test("TPM and RPM are one limit and go together", () => {
  assert.deepEqual(changesOf(edit("*", { rpm: "20" })), [{ model: "*", tpm: 1000, rpm: 20 }]);
  assert.deepEqual(changesOf(edit("B", { tpm: "" })), [{ model: "B", tpm: null, rpm: null }]);
  assert.deepEqual(changesOf(edit("A", { rpm: "5", budget: "1" })), [{ model: "A", budget: 1, tpm: null, rpm: 5 }]);
});

test("an old budget with more decimals stays as it is until someone types another", () => {
  const old = [row("*", { budget: 33.33333, own_budget: true })];
  assert.deepEqual(badCells(startEdit(old)), []);
  assert.deepEqual(changesOf(startEdit(old)), []);
  assert.deepEqual(changesOf(typing(old, "*", { rpm: "5" })), [{ model: "*", tpm: null, rpm: 5 }]);
});

test("back to the default sends that alone, whatever was typed", () => {
  assert.deepEqual(changesOf(edit("*", { reset: true, budget: "7" })), [{ model: "*", reset: true }]);
});

test("a cell that holds no number is named, and one of a row that is reset does not matter", () => {
  assert.deepEqual(badCells(startEdit(rows)), []);
  assert.deepEqual(badCells(edit("A", { budget: "1.234", rpm: "0" })), ["A budget", "A rpm"]);
  assert.deepEqual(badCells(edit("A", { budget: "1000000000" })), ["A budget"]);
  assert.deepEqual(badCells(edit("A", { tpm: "1000000000000" })), ["A tpm"]);
  assert.deepEqual(badCells(edit("*", { budget: "x", reset: true })), []);
});

test("an edit is about the values it was started with, whatever the table became meanwhile", () => {
  const started = edit("A", { budget: "35" });
  // Someone else saves another budget for B, and a model is added.
  const now = [rows[0], rows[1], { ...rows[2], budget: 9, own_budget: true }, row("C")];
  assert.deepEqual(changesOf(started), [{ model: "A", budget: 35 }]);
  assert.deepEqual(started.rows.map((x) => x.model), ["*", "A", "B"]);
  assert.deepEqual(changesOf(startEdit(now)), []);
});

test("own values can be given up, also a budget only LiteLLM has", () => {
  assert.equal(canGiveUp(rows[0]), true);
  assert.equal(canGiveUp(rows[1]), false);
  assert.equal(canGiveUp(rows[2]), true);
  const total = (own) => row("*", { budget: 50, litellm: { budget: 80, spent: 0, state: "differs", own } });
  assert.deepEqual([canGiveUp(total(true)), canGiveUp(total(false))], [true, false]);
});

test("an amount LiteLLM has already counted past blocks until the month is over", () => {
  const total = rows[0];
  const draft = (part) => ({ ...startEdit(rows).values["*"], ...part });
  const blockedUntilReset = (row, draft, scope = "team_user") => blocks(row, draft, scope);
  assert.equal(blockedUntilReset(total, draft({ budget: "40" })), true);
  assert.equal(blockedUntilReset(total, draft({ budget: "45" })), true);
  assert.equal(blockedUntilReset(total, draft({ budget: "46" })), false);
  assert.equal(blockedUntilReset(total, draft({ budget: "" })), false);
  assert.equal(blockedUntilReset(total, draft({ budget: "x" })), false);
  assert.equal(blockedUntilReset(total, draft({ reset: true })), true); // the common budget is 30
  assert.equal(blockedUntilReset(total, draft({})), false); // nothing changes
  assert.equal(blockedUntilReset(total, draft({ budget: "0" })), false); // $0 always blocks
  assert.equal(blockedUntilReset({ ...total, litellm: { budget: null, spent: null, state: "none" } }, draft({ budget: "1" })), false);
  assert.equal(blockedUntilReset({ ...total, litellm: null }, draft({ budget: "1" })), false);
  // A person's budget is not saved there.
  assert.equal(blockedUntilReset(total, draft({ budget: "40" }), "user"), false);
});

test("LiteLLM's budget is shown beside the total only when it says something else", () => {
  const total = (spent, budget, litellm) => besideTotal(row("*", { spent, budget, litellm }));
  assert.equal(total(45, 50, { budget: 50, spent: 45, state: "same" }), null);
  assert.equal(total(0, null, { budget: null, spent: 45, state: "none" }), null);
  assert.deepEqual(total(3, 50, { budget: 40, spent: 3, state: "differs" }), { budget: 40, spent: 3 });
  // Only LiteLLM has a budget: it is the one shown, and its spend counts.
  assert.equal(total(45, 50, { budget: 50, spent: 45.0000001, state: "only" }), null);
  assert.equal(total(null, 50, { budget: 50, spent: null, state: "only" }), null);
  assert.deepEqual(total(0, 50, { budget: 50, spent: 45, state: "only" }), { budget: 50, spent: 45 });
  assert.equal(besideTotal(row("A", { litellm: { tpm: 5, rpm: null } })), null);
});

test("the values of a subject are changed on its own page", () => {
  const own = (scope, more) => settingsOf({ scope, team_id: "", user_id: "", key_hash: "", key_owner: null, ...more });
  assert.equal(own("user", { user_id: "HONG" }), "/admin/users/HONG?tab=personal");
  assert.equal(own("team", { team_id: "x" }), "/admin/teams/x?tab=budget");
  assert.equal(own("team_user", { team_id: "x" }), "/admin/teams/x?tab=budget");
  assert.equal(own("team_user", { team_id: "x", user_id: "HONG" }), "/admin/teams/x?tab=budget");
  assert.equal(own("key", { key_hash: "k", key_owner: "a/b" }), "/admin/users/a%2Fb?tab=keys");
  assert.equal(own("key", { key_hash: "k" }), null, "the key of a system belongs to nobody's page");
});
