import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

// The module uses three others. They are put in front of it, without their imports and exports.
const read = (name) => readFile(new URL(`../src/lib/${name}.ts`, import.meta.url), "utf8");
const parts = await Promise.all(["budget-periods", "model-rate-limits", "model-budgets", "subject-limits"].map(read));
const source = parts.map((x) => x.replace(/^import .*$/gm, "")).join("\n");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { aboveMost, badCells, besideRate, besideTotal, blockedUntilReset: blocks, canGiveUp, canTakeOut, changedRate, changesOf, leftOut, limitsText, listedRows, lowerRate, raisableRows, raisedAmount, raisesOf, settingsOf, tooLittle, whyNoRaise, startEdit, withRow } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const row = (model, more) => ({
  model, usable: true, priced: true, spent: 0,
  budget: null, own_budget: false, other_budget: null, period: more?.budget == null ? null : "1mo", other_period: null,
  tpm: null, rpm: null, own_rate: false, other_tpm: null, other_rpm: null,
  litellm: null, raise: null, outside_total: false, other_outside_total: false, ...more,
});
const rows = [
  row("*", { budget: 50, own_budget: true, other_budget: 30, tpm: 1000, rpm: 10, other_period: "1d", litellm: { budget: 50, spent: 45, period: "1mo", state: "same", restarts: ["1d", "6h"] } }),
  row("A", { budget: 20, other_budget: 20 }),
  row("B", { tpm: 1200, rpm: null, own_rate: true }),
];
const typing = (rows, model, part) => {
  const { values } = startEdit(rows);
  return { rows, values: { ...values, [model]: { ...values[model], ...part } } };
};
const edit = (model, part) => typing(rows, model, part);

test("a rate is sent along only when it was changed", () => {
  const sent = [["", null], ["100", 100], [" 100 ", 100], ["", 100], ["200", 100], ["200", null], ["0", null]].map((x) => changedRate(...x));
  assert.deepEqual(sent, [null, null, null, null, 200, 200, 0]);
});

test("of two rates that both hold the lower one is shown", () => {
  assert.deepEqual([[null, null], [5, null], [null, 5], [7, 5], [0, 5]].map((x) => lowerRate(...x)), [null, 5, 5, 5, 0]);
});

test("nobody types more than the most they may", () => {
  const typed = [["", 5], ["5", 5], ["6", 5], ["1", 0], ["900000", null]];
  assert.deepEqual(typed.map((x) => aboveMost(...x)), [false, false, true, true, false]);
});

const limited = [row("*", { budget: 10 }), row("A", { budget: 5, raise: { budget: 9, until: "2027-01-01" } }), row("B", { tpm: 5 }), row("C", { budget: 3, usable: false })];

test("only a budget there is can be raised", () => {
  assert.deepEqual(raisableRows(limited).map((x) => x.model), ["*", "A", "C"]);
  assert.deepEqual(raisableRows([row("*"), row("A", { budget: 0 })]).map((x) => x.model), ["A"]);
});

test("a raise is more than the budget, and only what was typed is sent", () => {
  const of = (typed) => [raisesOf(limited, typed), tooLittle(limited, typed)];
  assert.deepEqual(of({}), [[], []]);
  assert.deepEqual(of({ "*": " $1,020.50 ", A: "" }), [[{ model: "*", budget: 1020.5 }], []]);
  assert.deepEqual(of({ "*": "10", A: "abc" }), [[], ["*", "A"]]);
  assert.deepEqual(of({ A: "9" }), [[], []], "as it is already");
  assert.deepEqual(of({ A: "6" }), [[{ model: "A", budget: 6 }], []], "less than the raise, more than the budget");
  assert.deepEqual(of({ "*": "0" }), [[], ["*"]]);
});

test("why nothing can be raised", () => {
  const old = (spent) => ({ budget: 20, spent, period: "1mo", state: "differs", restarts: [] });
  assert.equal(whyNoRaise(limited), null);
  assert.equal(whyNoRaise([row("*"), row("A", { tpm: 5 })]), "unlimited");
  assert.equal(whyNoRaise([row("*", { litellm: old(5) })]), "onlyOld");
  assert.equal(whyNoRaise([row("*", { budget: 10, litellm: old(20) })]), "oldUsedUp");
  assert.equal(whyNoRaise([row("*", { budget: 10, litellm: old(19.99) })]), null);
});

test("what applies while a budget is raised", () => {
  assert.deepEqual(limited.map(raisedAmount), [10, 9, null, 3]);
});

test("nothing typed is nothing to save", () => {
  assert.deepEqual(changesOf(startEdit(rows)), []);
  assert.deepEqual(changesOf(edit("*", { budget: " $50.00 ", tpm: "1,000" })), []);
});

test("only the changed row is sent, and the budget apart from TPM and RPM", () => {
  assert.deepEqual(changesOf(edit("A", { budget: "35.5" })), [{ model: "A", budget: 35.5, period: "1mo" }]);
  assert.deepEqual(changesOf(edit("A", { budget: "" })), [{ model: "A", budget: null }]);
  assert.deepEqual(changesOf(edit("A", { budget: "0" })), [{ model: "A", budget: 0, period: "1mo" }]);
});

test("TPM and RPM are one limit and go together", () => {
  assert.deepEqual(changesOf(edit("*", { rpm: "20" })), [{ model: "*", tpm: 1000, rpm: 20 }]);
  assert.deepEqual(changesOf(edit("B", { tpm: "" })), [{ model: "B", tpm: null, rpm: null }]);
  assert.deepEqual(changesOf(edit("A", { rpm: "5", budget: "1" })), [{ model: "A", budget: 1, period: "1mo", tpm: null, rpm: 5 }]);
});

test("an old budget with more decimals stays as it is until someone types another", () => {
  const old = [row("*", { budget: 33.33333, own_budget: true })];
  assert.deepEqual(badCells(startEdit(old)), []);
  assert.deepEqual(changesOf(startEdit(old)), []);
  assert.deepEqual(changesOf(typing(old, "*", { rpm: "5" })), [{ model: "*", tpm: null, rpm: 5 }]);
});

const named = (choice) => ({ choice, count: "", unit: "d" });
const custom = (count, unit) => ({ choice: "custom", count, unit });

test("another period is a change too, and goes with the amount", () => {
  assert.deepEqual(changesOf(edit("A", { period: named("1d") })), [{ model: "A", budget: 20, period: "1d" }]);
  assert.deepEqual(changesOf(edit("A", { period: custom("6", "h"), budget: "2" })), [{ model: "A", budget: 2, period: "6h" }]);
  assert.deepEqual(changesOf(edit("A", { period: named("1mo") })), []);
});

test("without an amount there is no period to save, whatever is chosen", () => {
  assert.deepEqual(changesOf(edit("B", { period: named("1d") })), []);
  assert.deepEqual(changesOf(edit("A", { budget: "", period: named("1d") })), [{ model: "A", budget: null }]);
  assert.deepEqual(badCells(edit("B", { period: custom("7", "d") })), []);
  // The first budget of a row is for a month until someone chooses.
  assert.deepEqual(changesOf(edit("B", { budget: "5" })), [{ model: "B", budget: 5, period: "1mo" }]);
});

test("a period that cannot be chosen is named", () => {
  assert.deepEqual(badCells(edit("A", { period: custom("7", "d") })), ["A period"]);
  assert.deepEqual(badCells(edit("A", { period: custom("5", "h"), budget: "x" })), ["A budget", "A period"]);
  assert.deepEqual(badCells(edit("A", { period: custom("", "d"), reset: true })), []);
});

test("a budget that never starts again keeps doing so until someone changes it", () => {
  const never = [row("*", { budget: 50, own_budget: true, period: null, litellm: { budget: 50, spent: 45, period: null, state: "only" } })];
  assert.deepEqual(changesOf(startEdit(never)), []);
  assert.deepEqual(changesOf(typing(never, "*", { rpm: "5" })), [{ model: "*", tpm: null, rpm: 5 }]);
  assert.deepEqual(changesOf(typing(never, "*", { period: named("1mo") })), [{ model: "*", budget: 50, period: "1mo" }]);
  assert.deepEqual(changesOf(typing(never, "*", { budget: "60" })), [{ model: "*", budget: 60, period: "1mo" }]);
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
  assert.deepEqual(changesOf(started), [{ model: "A", budget: 35, period: "1mo" }]);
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

test("a model without any limit has no row, whatever was spent on it", () => {
  const isListed = (more) => listedRows([row("*"), row("A", more)]).length === 2;
  assert.deepEqual(listedRows([row("*"), row("A")]).map((x) => x.model), ["*"]);
  assert.equal(isListed({ spent: 12 }), false);
  assert.equal(isListed({ usable: false, spent: 12 }), false);
  assert.equal(isListed({ budget: 0 }), true);
  assert.equal(isListed({ tpm: 5 }), true);
  assert.equal(isListed({ rpm: 5 }), true);
  assert.equal(isListed({ litellm: { tpm: 5, rpm: null } }), true);
  // Its own "no limit" keeps the default from applying.
  assert.equal(isListed({ own_budget: true, other_budget: 10 }), true);
  assert.equal(isListed({ own_rate: true, other_tpm: 10 }), true);
});

test("a model added to an edit keeps what was typed for the others, also one allowed only since", () => {
  const more = withRow(edit("A", { budget: "35" }), row("C"));
  assert.deepEqual(more.rows.map((x) => x.model), ["*", "A", "B", "C"]);
  assert.deepEqual(changesOf(more), [{ model: "A", budget: 35, period: "1mo" }]);
  more.values.C.tpm = "500";
  assert.deepEqual(changesOf(more), [{ model: "A", budget: 35, period: "1mo" }, { model: "C", tpm: 500, rpm: null }]);
});

test("an amount LiteLLM has already counted past blocks until its count starts again", () => {
  const total = rows[0];
  const draft = (part) => ({ ...startEdit(rows).values["*"], ...part });
  const blockedUntilReset = (row, draft, scope = "team_user") => blocks(row, draft, scope);
  assert.equal(blockedUntilReset(total, draft({ budget: "40" })), true);
  assert.equal(blockedUntilReset(total, draft({ budget: "45" })), true);
  assert.equal(blockedUntilReset(total, draft({ budget: "46" })), false);
  assert.equal(blockedUntilReset(total, draft({ budget: "" })), false);
  assert.equal(blockedUntilReset(total, draft({ budget: "x" })), false);
  // The common budget is 30 a day. LiteLLM forgets the 45 when what is chosen began later than its own period.
  assert.equal(blockedUntilReset(total, draft({ reset: true })), false);
  assert.equal(blockedUntilReset({ ...total, other_period: "1mo" }, draft({ reset: true })), true);
  assert.equal(blockedUntilReset({ ...total, other_period: "1mo" }, draft({ reset: true }), "team"), false); // no default is kept there
  assert.equal(blockedUntilReset(total, draft({ budget: "40", period: named("1d") })), false);
  assert.equal(blockedUntilReset(total, draft({ budget: "40", period: named("7d") })), true); // Monday was before the first
  assert.equal(blockedUntilReset(total, draft({ budget: "40", period: custom("60", "d") })), false); // from today
  const tenDays = { ...total, period: "10d", other_period: "10d", litellm: { ...total.litellm, period: "10d" } };
  assert.equal(blockedUntilReset(tenDays, { ...draft({ budget: "40" }), period: custom("10", "d") }), true); // they go on
  assert.equal(blockedUntilReset(tenDays, draft({ reset: true })), true);
  assert.equal(blockedUntilReset({ ...tenDays, litellm: { ...total.litellm, restarts: ["10d"] } }, draft({ reset: true })), false);
  assert.equal(blockedUntilReset(total, draft({ budget: "40", period: custom("7", "d") })), false); // cannot be saved
  assert.equal(blockedUntilReset({ ...total, litellm: { ...total.litellm, period: null, restarts: ["1mo"] } }, draft({ budget: "40" })), false);
  assert.equal(blockedUntilReset(total, draft({ period: custom("60", "d") })), false); // 45 of 50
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
  assert.deepEqual(total(3, 50, { budget: 40, spent: 3, period: "1d", state: "differs" }), { budget: 40, spent: 3, period: "1d" });
  // Only LiteLLM has a budget: it is the one shown, and its spend counts.
  assert.equal(total(45, 50, { budget: 50, spent: 45.0000001, state: "only" }), null);
  assert.equal(total(null, 50, { budget: 50, spent: null, state: "only" }), null);
  assert.deepEqual(total(0, 50, { budget: 50, spent: 45, period: null, state: "only" }), { budget: 50, spent: 45, period: null });
  assert.equal(besideTotal(row("A", { litellm: { tpm: 5, rpm: null } })), null);
});

test("LiteLLM's TPM and RPM are shown beside the total only when they say something else", () => {
  const total = (rate, litellm) => ["tpm", "rpm"].map((kind) => besideRate(row("*", { ...rate, litellm: litellm && { budget: null, spent: 0, state: "none", ...litellm } }), kind));
  assert.deepEqual(total({ tpm: 1000, rpm: 10 }, { tpm: 1000, rpm: 10 }), [null, null]);
  assert.deepEqual(total({ tpm: 1000, rpm: 10 }, { tpm: 800, rpm: null }), [800, null]);
  assert.deepEqual(total({ tpm: null, rpm: null }, { tpm: null, rpm: 5 }), [null, 5]);
  assert.deepEqual(total({ tpm: 1000, rpm: 10 }, null), [null, null], "defaults and groups are not kept there");
  // Those of one model count on their own, whatever is set here.
  assert.equal(besideRate(row("A", { tpm: 5, litellm: { tpm: 5, rpm: null } }), "tpm"), 5);
});

test("TPM and RPM over all models are saved wherever the total is", () => {
  const start = startEdit([row("*")]);
  start.values["*"].tpm = "50,000";
  assert.deepEqual(changesOf(start), [{ model: "*", tpm: 50000, rpm: null }]);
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

const marked = [row("*", { budget: 50, without: ["B"] }), row("A", { budget: 20 }), row("B", { outside_total: true, budget_from: "vip" })];

test("a model is taken out of the total, and only that is sent", () => {
  const { values } = startEdit(marked);
  assert.deepEqual(Object.values(values).map((x) => x.outside), [false, false, true]);
  assert.deepEqual(changesOf(startEdit(marked)), []);
  assert.deepEqual(changesOf(typing(marked, "A", { outside: true })), [{ model: "A", outside_total: true }]);
  assert.deepEqual(changesOf(typing(marked, "B", { outside: false })), [{ model: "B", outside_total: false }]);
  assert.deepEqual(changesOf(typing(marked, "A", { outside: true, budget: "", rpm: "5" })), [{ model: "A", budget: null, tpm: null, rpm: 5, outside_total: true }]);
  assert.deepEqual(changesOf(typing(marked, "B", { outside: false, reset: true })), [{ model: "B", reset: true }]);
});

test("only models can be taken out, and only of the total of people", () => {
  const of = (scope, model) => canTakeOut({ scope }, row(model));
  assert.deepEqual(["user", "group", "team", "team_user", "key"].map((x) => of(x, "A")), [true, true, false, false, false]);
  assert.equal(of("user", "*"), false);
});

test("a model outside the total has a row, also without any limit", () => {
  assert.deepEqual(listedRows([...marked, row("C")]).map((x) => x.model), ["*", "A", "B"]);
  // The total of a key leaves out what is marked for its owner, not for the key.
  assert.deepEqual(listedRows([row("*", { without: ["B"] }), row("A"), row("B")]).map((x) => x.model), ["*", "B"]);
});

test("the models that the total leaves out stand apart, and change place as soon as that is chosen", () => {
  const names = (rows, values) => leftOut(rows, values).map((x) => x.model);
  assert.deepEqual(names(marked), ["B"]);
  assert.deepEqual(names(marked, startEdit(marked).values), ["B"]);
  assert.deepEqual(names(marked, typing(marked, "A", { outside: true }).values), ["A", "B"]);
  assert.deepEqual(names(marked, typing(marked, "B", { outside: false }).values), []);
  // What applies without the subject's own values decides once these are given up.
  assert.deepEqual(names(marked, typing(marked, "B", { reset: true }).values), []);
  const own = [row("*"), row("A", { other_outside_total: true })];
  assert.deepEqual(names(own), []);
  assert.deepEqual(names(own, typing(own, "A", { reset: true }).values), ["A"]);
  // Nobody can choose it for a key.
  const ofKey = [row("*", { without: ["B"] }), row("A"), row("B")];
  assert.deepEqual(names(ofKey), ["B"]);
  assert.deepEqual(names(ofKey, startEdit(ofKey).values), ["B"]);
  assert.deepEqual(names([row("*", { without: [] }), row("A")]), []);
});

test("a rate is said without what has no limit", () => {
  assert.equal(limitsText({ tpm: 5000, rpm: 10 }), "TPM 5,000, RPM 10");
  assert.equal(limitsText({ tpm: null, rpm: 0 }), "RPM 0");
  assert.equal(limitsText({ tpm: null, rpm: null }), "");
  assert.equal(limitsText(null), "");
});
