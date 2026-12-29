import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

// The module uses the name of all models from another, which is put in front of it without its imports.
const read = (name) => readFile(new URL(`../src/lib/${name}.ts`, import.meta.url), "utf8");
const parts = await Promise.all(["budget-periods", "model-budgets", "model-rate-limits"].map(read));
const source = parts.map((x) => x.replace(/^import .*$/gm, "")).join("\n");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { apart, byModel, kindsSet, limitsInTeam, limitsOfKey, limitsOfUser, replaced, parseLimit, rulesInTeam, rulesOfKey, rulesOfUser, totalRate } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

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

test("a limit over all models is no model of the lists", () => {
  const all = ["user", "team_user", "team", "key"].map((scope) => limit(scope, { model: "*", team_id: scope.startsWith("team") ? "x" : "" }));
  assert.deepEqual(limitsOfUser([...mine, ...all]), limitsOfUser(mine));
  assert.deepEqual(rows([...mine, ...all], key("k1")), rows(mine, key("k1")));
  for (const scope of ["team", "team_user"]) assert.deepEqual(limitsInTeam([...mine, ...all], { team_id: "x" }, scope), limitsInTeam(mine, { team_id: "x" }, scope));
});

test("over all models the smaller of the gateway's and LiteLLM's TPM and RPM counts", () => {
  const rate = (tpm, rpm) => ({ tpm, rpm });
  const total = (scope, tpm, rpm, more) => limit(scope, { model: "*", tpm, rpm, ...more });
  const none = rate(null, null);
  assert.deepEqual(totalRate([], none), none);
  assert.deepEqual(totalRate([total("user", 1000, null)], none), rate(1000, null));
  assert.deepEqual(totalRate([], rate(500, 5)), rate(500, 5));
  assert.deepEqual(totalRate([total("user", 1000, 3)], rate(500, 5)), rate(500, 3));
  // No limit on one side leaves the other's.
  assert.deepEqual(totalRate([total("user", null, null)], rate(500, null)), rate(500, null));
  assert.deepEqual(totalRate([limit("user", { rpm: 2 })], none), none, "a limit of one model is not over all of them");
});

test("the limits of one key, person or team are told apart", () => {
  const all = [
    limit("key", { model: "*", rpm: 30 }), limit("key", { model: "*", key_hash: "k1", rpm: 50 }), limit("user", { model: "*", rpm: 100, source: "group" }),
    limit("team", { model: "*", team_id: "x", rpm: 500 }), limit("team_user", { model: "*", team_id: "x", rpm: 60 }), limit("team", { model: "*", team_id: "y", rpm: 1 }),
  ];
  const rpm = (rules) => totalRate(rules, { tpm: null, rpm: null }).rpm;
  assert.equal(rpm(rulesOfKey(all, "k1")), 50);
  assert.equal(rpm(rulesOfKey(all, "k2")), 30);
  assert.equal(rpm(rulesOfUser(all)), 100);
  assert.equal(rpm(rulesInTeam(all, "x", "team")), 500);
  assert.equal(rpm(rulesInTeam(all, "x", "team_user")), 60);
  assert.equal(rpm(rulesInTeam(all, "z", "team")), null);
});

test("only TPM or RPM that is set somewhere gets a place, TPM first", () => {
  const rate = (tpm, rpm) => ({ tpm, rpm });
  assert.deepEqual(kindsSet([]), []);
  assert.deepEqual(kindsSet([rate(null, null)]), []);
  assert.deepEqual(kindsSet([rate(null, 3)]), ["rpm"]);
  assert.deepEqual(kindsSet([rate(null, 3), rate(1000, null)]), ["tpm", "rpm"]);
});

test("what the total leaves out has a row of its own, also without a limit", () => {
  const models = [{ model: "A", tpm: 5, rpm: null }, { model: "B", tpm: null, rpm: 7 }];
  assert.deepEqual(apart(models, ["B", "C"]), [[models[0]], [models[1], { model: "C", tpm: null, rpm: null }]]);
  assert.deepEqual(apart(models, []), [models, []]);
});
