import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/model-rate-limits.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { byModel, limitsInTeam, limitsOfKey, limitsOfUser, replaced, changeableSubject, ownsRule, parseLimit } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const limit = (scope, more = {}) => ({ rule_id: "r", model: "A", scope, team_id: "", user_id: "", key_hash: "", rpm: 1, tpm: null, source: "default", ...more });

test("an empty field means unlimited, and only whole numbers from 1 are limits", () => {
  assert.equal(parseLimit(""), null);
  assert.equal(parseLimit("  "), null);
  assert.equal(parseLimit("200,000"), 200000);
  assert.equal(parseLimit(" 60 "), 60);
  for (const bad of ["0", "-1", "1.5", "1e3", "abc", "9999999999999"]) assert.equal(parseLimit(bad), undefined, bad);
});

test("on a user's page a change is for that user, never for the whole team or everyone", () => {
  const page = { userId: "HONG" };
  assert.deepEqual(changeableSubject(limit("user", { user_id: "HONG" }), page), { team_id: "", user_id: "HONG", key_hash: "" });
  assert.deepEqual(changeableSubject(limit("team_user", { team_id: "x", user_id: "HONG", source: "team" }), page), { team_id: "x", user_id: "HONG", key_hash: "" });
  assert.deepEqual(changeableSubject(limit("key", { key_hash: "k" }), page), { team_id: "", user_id: "", key_hash: "k" });
  assert.equal(changeableSubject(limit("key"), page), null);
  assert.equal(changeableSubject(limit("team", { team_id: "x" }), page), null);
});

test("on a team's page a change is for the team or one of its members", () => {
  const page = { teamId: "x" };
  assert.deepEqual(changeableSubject(limit("team", { team_id: "x" }), page), { team_id: "x", user_id: "", key_hash: "" });
  assert.deepEqual(changeableSubject(limit("team_user", { team_id: "x" }), page), { team_id: "x", user_id: "", key_hash: "" });
  assert.deepEqual(changeableSubject(limit("team_user", { team_id: "x", user_id: "KIM" }), page), { team_id: "x", user_id: "KIM", key_hash: "" });
});

test("only the page's own rule can be removed there", () => {
  assert.equal(ownsRule(limit("user"), { userId: "HONG" }), false);
  assert.equal(ownsRule(limit("user", { source: "exception" }), { userId: "HONG" }), true);
  assert.equal(ownsRule(limit("team_user", { team_id: "x", source: "team" }), { userId: "HONG" }), false);
  assert.equal(ownsRule(limit("team", { team_id: "x", source: "exception" }), { userId: "HONG" }), false);
  assert.equal(ownsRule(limit("team_user", { team_id: "x", source: "team" }), { teamId: "x" }), true);
  assert.equal(ownsRule(limit("team", { team_id: "x" }), { teamId: "x" }), false);
});

test("limits are listed per model, from the person to the team", () => {
  const listed = byModel([limit("team", { model: "B" }), limit("team"), limit("key"), limit("user"), limit("team_user")]);
  assert.deepEqual(listed.map(([model, limits]) => [model, limits.map((x) => x.scope)]), [["A", ["user", "team_user", "key", "team"]], ["B", ["team"]]]);
});

test("a new exception starts from the limit it replaces", () => {
  const rule = (scope, rpm, subject = {}) => ({ model: "A", scope, team_id: "", user_id: "", key_hash: "", rpm, tpm: null, ...subject });
  const limits = [
    rule("user", 100), rule("team_user", 60), rule("team_user", 90, { team_id: "x" }), rule("key", 30), rule("key", 50, { key_hash: "k1" }),
    { ...rule("user", 7), model: "B" },
  ];
  const start = (scope, subject = {}, model = "A") => replaced(limits, { model, scope, team_id: "", user_id: "", key_hash: "", ...subject })?.rpm;
  assert.equal(start("user", { user_id: "hong" }), 100);
  assert.equal(start("user", { user_id: "hong" }, "B"), 7);
  assert.equal(start("team_user", { team_id: "y", user_id: "hong" }), 60);
  assert.equal(start("team_user", { team_id: "x", user_id: "hong" }), 90);
  assert.equal(start("key", { key_hash: "k2" }), 30);
  assert.equal(start("key", { key_hash: "k1" }), 50);
  assert.equal(start("team", { team_id: "x" }), undefined);
});

const mine = [
  limit("user", { user_id: "HONG", rpm: 100, tpm: 200 }),
  limit("team_user", { team_id: "x", user_id: "HONG", rpm: 90 }),
  limit("team_user", { team_id: "y", user_id: "HONG", rpm: 20 }),
  limit("key", { rpm: 30 }),
  limit("key", { key_hash: "k1", rpm: 50 }),
  limit("team", { team_id: "x", rpm: 500 }),
  limit("user", { model: "B", user_id: "HONG", rpm: 40 }),
  limit("team", { model: "C", team_id: "x", rpm: 9 }),
];
const key = (token, more = {}) => ({ token, model_rpm_limit: null, model_tpm_limit: null, model_rpm_inherited: false, model_tpm_inherited: false, ...more });
const rows = (limits, of) => limitsOfKey(limits, of).map((x) => [x.model, x.rpm, x.tpm]);

test("a key shows the limits set for keys, not those of its owner or team", () => {
  assert.deepEqual(rows(mine, key("k1")), [["A", 50, null]]);
  assert.deepEqual(rows(mine, key("k2")), [["A", 30, null]]);
  assert.deepEqual(rows(mine.filter((x) => x.scope !== "key"), key("k1")), []);
  assert.deepEqual(rows([limit("key", { key_hash: "k1", rpm: null })], key("k1")), [], "an exception without a limit is no limit");
});

test("the limits LiteLLM applies to the key count as well, the smaller one first", () => {
  assert.deepEqual(rows(mine, key("k1", { model_rpm_limit: { A: 10, D: 5 }, model_tpm_limit: { A: 900 } })), [["A", 10, 900], ["D", 5, null]]);
  // LiteLLM falls back to the team's when the key has none. Those are on the team's page.
  assert.deepEqual(rows(mine, key("k1", { model_rpm_limit: { A: 10, D: 5 }, model_rpm_inherited: true })), [["A", 50, null]]);
});

test("the personal page lists what is added up over the user's personal keys, per model", () => {
  const more = [...mine, limit("user", { model: "E", rpm: null })];
  assert.deepEqual(limitsOfUser(more), [{ model: "A", rpm: 100, tpm: 200 }, { model: "B", rpm: 40, tpm: null }]);
  assert.deepEqual(limitsOfUser([]), []);
});

test("a team's page lists what is added up in the team, per model", () => {
  const free = { rpm: null, tpm: null };
  assert.deepEqual(limitsInTeam(mine, { team_id: "x" }), [
    { model: "A", team: { rpm: 500, tpm: null }, team_user: { rpm: 90, tpm: null } },
    { model: "C", team: { rpm: 9, tpm: null }, team_user: free },
  ]);
  assert.deepEqual(limitsInTeam(mine, { team_id: "z" }), []);
  // LiteLLM's own limits of the team count as well, the smaller one first.
  assert.deepEqual(limitsInTeam(mine, { team_id: "x", model_rpm_limit: { A: 700, C: 4 }, model_tpm_limit: { D: 800 } }), [
    { model: "A", team: { rpm: 500, tpm: null }, team_user: { rpm: 90, tpm: null } },
    { model: "C", team: { rpm: 4, tpm: null }, team_user: free },
    { model: "D", team: { rpm: null, tpm: 800 }, team_user: free },
  ]);
});
