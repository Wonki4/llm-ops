import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

// The module uses another one. It is put in front of it, without its imports.
const read = (name) => readFile(new URL(`../src/lib/${name}.ts`, import.meta.url), "utf8");
const parts = await Promise.all(["model-rate-limits", "input-rules"].map(read));
const source = parts.map((x) => x.replace(/^import .*$/gm, "")).join("\n");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { addRow, draftOf, isSaved, modelPath, problemsOf, removeRow, setRow, stepsOf } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const MODELS = ["glm", "glm-long", "glm-vision"];
const RULE = {
  text: [{ up_to: 24000, model: "glm" }, { up_to: null, model: "glm-long" }],
  media: [{ up_to: null, model: "glm-vision" }],
  count_on_server: false,
};
const COUNTED = { ...RULE, count_on_server: true };
const row = (upTo, model) => ({ upTo, model });
const text = (...rows) => ({ text: rows, media: null, countOnServer: false });
const problems = (draft, models = MODELS) => problemsOf(draft, models);

test("a new rule starts with the model itself, and asks who takes longer ones", () => {
  assert.deepEqual(draftOf("glm", null), text(row("", "glm"), row("", "")));
});

test("the form starts from what is saved and gives it back", () => {
  const draft = draftOf("glm", RULE);
  assert.deepEqual(draft, { text: [row("24,000", "glm"), row("", "glm-long")], media: [row("", "glm-vision")], countOnServer: false });
  assert.deepEqual(stepsOf(draft), RULE);
  assert.deepEqual(stepsOf(draftOf("glm", COUNTED)), COUNTED);
  assert.deepEqual(stepsOf(draftOf("glm", { ...RULE, media: null })), { ...RULE, media: null });
});

test("a number may be typed with commas and spaces, a name with spaces around it", () => {
  assert.deepEqual(stepsOf(text(row(" 24,000 ", " glm "), row("", "glm-long"))), { ...RULE, media: null });
});

test("only another rule than the saved one can be saved", () => {
  assert.equal(isSaved(draftOf("glm", RULE), RULE), true);
  assert.equal(isSaved(text(row("24000", "glm"), row("", "glm-long")), { ...RULE, media: null }), true);
  assert.equal(isSaved(text(row("24000", "glm"), row("", "glm-long")), RULE), false);
  assert.equal(isSaved(draftOf("glm", null), null), false);
  assert.equal(isSaved(draftOf("glm", COUNTED), COUNTED), true);
  assert.equal(isSaved(draftOf("glm", COUNTED), RULE), false);
  assert.equal(isSaved(draftOf("glm", RULE), COUNTED), false);
});

test("a backend from before somebody could choose guesses the length", () => {
  const before = { text: RULE.text, media: RULE.media };
  assert.equal(draftOf("glm", before).countOnServer, false);
  assert.equal(isSaved(draftOf("glm", before), before), true);
});

test("a model is added below the others, up to five", () => {
  const rows = [row("5", "glm"), row("", "glm-long")];
  assert.deepEqual(addRow(rows), [...rows, row("", "")]);
  assert.deepEqual(addRow([row("", "glm")]), [row("", "glm"), row("", "")]);
  const full = Array(5).fill(row("", "glm"));
  assert.equal(addRow(full), full);
  assert.deepEqual(rows, [row("5", "glm"), row("", "glm-long")], "the old rows stay as they are");
});

test("what a removed model took goes to the one below it, and from the lowest to the one above", () => {
  const rows = [row("5", "glm"), row("9", "glm-long"), row("", "glm-vision")];
  assert.deepEqual(removeRow(rows, 0), [row("9", "glm-long"), row("", "glm-vision")]);
  assert.deepEqual(removeRow(rows, 1), [row("5", "glm"), row("", "glm-vision")]);
  assert.deepEqual(removeRow(rows, 2), [row("5", "glm"), row("", "glm-long")]);
  assert.deepEqual(addRow(removeRow(rows, 2)), [row("5", "glm"), row("", "glm-long"), row("", "")], "its old number does not come back");
});

test("one model always stays, and a cell is changed alone", () => {
  const rows = [row("5", "glm"), row("", "glm-long")];
  assert.deepEqual(removeRow([rows[1]], 0), [rows[1]]);
  assert.deepEqual(setRow(rows, 0, { upTo: "7" }), [row("7", "glm"), rows[1]]);
});

test("nothing is wrong with a rule that can be saved", () => {
  assert.deepEqual(problems(draftOf("glm", RULE)), {});
  assert.deepEqual(problems({ text: [row("", "glm")], media: [row("", "glm-vision")] }), {});
  assert.deepEqual(problems(text(row("1", "glm"), row("2", "glm-long"), row("999,999,999", "glm"), row("", "glm-long"))), {});
});

test("each wrong cell says what is wrong with it", () => {
  assert.deepEqual(problems(draftOf("glm", null)), { "text.0.upTo": "noNumber", "text.1.model": "noModel" });
  for (const typed of ["", "0", "-5", "1.5", "abc", "1000000000"]) {
    assert.deepEqual(problems(text(row(typed, "glm"), row("", "glm-long"))), { "text.0.upTo": "noNumber" }, typed);
  }
  assert.deepEqual(problems(text(row("9", "glm"), row("9", "glm-long"), row("", "glm"))), { "text.1.upTo": "notHigher" });
  assert.deepEqual(problems(text(row("9", "glm"), row("", "gone"))), { "text.1.model": "unknownModel" });
  assert.deepEqual(problems(text(row("9", "glm-long"), row("10", "glm"), row("", "glm"))), { "text.2.model": "sameModel" });
  assert.deepEqual(problems({ ...draftOf("glm", RULE), media: [row("", "")] }), { "media.0.model": "noModel" });
});

test("a row without a number does not make the next one wrong", () => {
  assert.deepEqual(problems(text(row("9", "glm"), row("x", "glm-long"), row("5", "glm"), row("", "glm-long"))), { "text.1.upTo": "noNumber", "text.2.upTo": "notHigher" });
});

test("a rule calls at least two models, and says so once the cells are right", () => {
  assert.deepEqual(problems(text(row("", "glm-long"))), { rule: "oneModel" });
  assert.deepEqual(problems({ text: [row("", "glm")], media: [row("", "glm")] }), { rule: "oneModel" });
  assert.deepEqual(problems(text(row("", "gone"))), { "text.0.model": "unknownModel" });
});

test("names are not checked while nobody knows them", () => {
  assert.deepEqual(problems(text(row("9", "glm"), row("", "gone")), null), {});
});

test("the texts are there in both languages, and say no range in words", async () => {
  const [ko, en] = await Promise.all(["ko", "en"].map(async (x) => JSON.parse(await readFile(new URL(`../messages/${x}.json`, import.meta.url), "utf8")).inputRules));
  const keys = (x) => Object.entries(x).flatMap(([key, value]) => (typeof value === "object" ? keys(value).map((k) => `${key}.${k}`) : [key]));
  assert.deepEqual(keys(ko), keys(en));
  const screen = await readFile(new URL("../src/components/model-input-rules.tsx", import.meta.url), "utf8");
  for (const [, key] of screen.matchAll(/\bt\("([\w.]+)"/g)) assert.ok(keys(ko).includes(key), key);
  assert.doesNotMatch(JSON.stringify(ko), /토큰까지|이하|초과|그보다/);
});

test("the page of a model is found by names with slashes and other signs", () => {
  assert.equal(modelPath("org/glm 5#1", "inputs"), "/admin/models/detail/org/glm%205%231?tab=inputs");
});
