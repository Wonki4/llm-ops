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
const key = (token, team_id, more = {}) => ({ token, team_id, rpm_limit: null, tpm_limit: null, model_rpm_limit: null, model_tpm_limit: null, ...more });
const rows = (limits, of) => limitsOfKey(limits, of).map((x) => [x.model, x.rpm, x.tpm]);

test("a key can use a model up to the smallest limit a call with it counts against", () => {
  assert.deepEqual(rows(mine, key("k1", "x")), [["A", 50, 200], ["B", 40, null], ["C", 9, null]]);
  assert.deepEqual(rows(mine, key("k2", "y")), [["A", 20, 200], ["B", 40, null]]);
  // A personal key has no team, and a model nothing limits is left out.
  assert.deepEqual(rows(mine, key("k3", null)), [["A", 30, 200], ["B", 40, null]]);
});

test("the limits LiteLLM applies to the key count as well", () => {
  const more = { model_rpm_limit: { A: 10, D: 5 }, model_tpm_limit: { A: 900 }, tpm_limit: 150 };
  assert.deepEqual(rows(mine, key("k1", "x", more)), [["A", 10, 150], ["B", 40, 150], ["C", 9, 150], ["D", 5, 150]]);
  assert.deepEqual(rows([], key("k1", "x", { rpm_limit: 7 })), [], "a limit over all models is no model's own");
});

test("a key gets no more of a model than its owner's account may use in all", () => {
  const account = { rpm_limit: 25, tpm_limit: 120 };
  const of = (more) => limitsOfKey(mine, key("k3", null, more), account).map((x) => [x.model, x.rpm, x.tpm]);
  assert.deepEqual(of(), [["A", 25, 120], ["B", 25, 120]]);
  assert.deepEqual(of({ rpm_limit: 7 }), [["A", 7, 120], ["B", 7, 120]]);
});

test("the personal page lists what is added up over all of the user's keys, per model", () => {
  const more = [...mine, limit("user", { model: "E", rpm: null })];
  assert.deepEqual(limitsOfUser(more), mine.filter((x) => x.scope === "user").map(({ model, rpm, tpm }) => ({ model, rpm, tpm })));
  assert.deepEqual(limitsOfUser([]), []);
});

test("a team's page lists what is added up in the team, per model", () => {
  const free = { rpm: null, tpm: null };
  assert.deepEqual(limitsInTeam(mine, "x"), [
    { model: "A", team_user: { rpm: 90, tpm: null }, team: { rpm: 500, tpm: null } },
    { model: "C", team_user: free, team: { rpm: 9, tpm: null } },
  ]);
  assert.deepEqual(limitsInTeam(mine, "z"), []);
});
