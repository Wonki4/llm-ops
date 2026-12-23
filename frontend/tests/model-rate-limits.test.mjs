import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/model-rate-limits.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { byModel, kindsSet, limitsInTeam, limitsOfKey, limitsOfUser, replaced, parseLimit } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const limit = (scope, more = {}) => ({ rule_id: "r", model: "A", scope, team_id: "", user_id: "", key_hash: "", rpm: 1, tpm: null, source: "default", ...more });

test("an empty field means unlimited, and only whole numbers from 1 are limits", () => {
  assert.equal(parseLimit(""), null);
  assert.equal(parseLimit("  "), null);
  assert.equal(parseLimit("200,000"), 200000);
  assert.equal(parseLimit(" 60 "), 60);
  for (const bad of ["0", "-1", "1.5", "1e3", "abc", "9999999999999"]) assert.equal(parseLimit(bad), undefined, bad);
});

test("limits are listed per model, from the person to the team", () => {
  const listed = byModel([limit("team", { model: "B" }), limit("team"), limit("key"), limit("user"), limit("team_user")]);
  assert.deepEqual(listed.map(([model, limits]) => [model, limits.map((x) => x.scope)]), [["A", ["user", "team_user", "key", "team"]], ["B", ["team"]]]);
});

test("the most specific limit applies", () => {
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

test("a team's page lists the limits of the team and those of the user in it apart, per model", () => {
  const team = { team_id: "x", model_rpm_limit: { A: 700, C: 4 }, model_tpm_limit: { D: 800 } };
  assert.deepEqual(limitsInTeam(mine, { team_id: "x" }, "team"), [{ model: "A", rpm: 500, tpm: null }, { model: "C", rpm: 9, tpm: null }]);
  // LiteLLM's own limits of the team count as well, the smaller one first.
  assert.deepEqual(limitsInTeam(mine, team, "team"), [{ model: "A", rpm: 500, tpm: null }, { model: "C", rpm: 4, tpm: null }, { model: "D", rpm: null, tpm: 800 }]);
  // They are for the whole team, not for each person.
  assert.deepEqual(limitsInTeam(mine, team, "team_user"), [{ model: "A", rpm: 90, tpm: null }]);
  assert.deepEqual(limitsInTeam(mine, { team_id: "z" }, "team_user"), []);
});

test("only TPM or RPM that is set somewhere gets a place, TPM first", () => {
  const rate = (tpm, rpm) => ({ tpm, rpm });
  assert.deepEqual(kindsSet([]), []);
  assert.deepEqual(kindsSet([rate(null, null)]), []);
  assert.deepEqual(kindsSet([rate(null, 3)]), ["rpm"]);
  assert.deepEqual(kindsSet([rate(null, 3), rate(1000, null)]), ["tpm", "rpm"]);
});
