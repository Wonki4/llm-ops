import assert from "node:assert/strict";
import { readFile, readdir } from "node:fs/promises";
import test from "node:test";
import { IntlMessageFormat } from "intl-messageformat";
import ts from "typescript";

const root = new URL("../", import.meta.url);
const read = (path) => readFile(new URL(path, root), "utf8");
const source = await read("src/lib/questions.ts");
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { QUESTIONS, linesOf } = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);

const words = Object.fromEntries(
  await Promise.all(["ko", "en"].map(async (locale) => [locale, JSON.parse(await read(`messages/${locale}.json`)).ask])),
);
const deployments = await Promise.all(["ko", "en"].map(async (locale) => JSON.parse(await read(`messages/${locale}.json`)).adminDeployments));
const screens = await Promise.all(
  (await readdir(new URL("src/", root), { recursive: true }))
    .filter((path) => /\.tsx?$/.test(path))
    .map(async (path) => [path, await read(`src/${path}`)]),
);
const names = Object.keys(QUESTIONS);
const said = (locale, name, values) =>
  linesOf(
    (part) => part in words[locale][name],
    (part) => new IntlMessageFormat(words[locale][name][part], locale).format(values),
  );

test("no screen asks with the browser's own window", () => {
  const asking = screens.filter(([, text]) => /(?<![.\w])(window\.)?(confirm|alert|prompt)\(/.test(text)).map(([path]) => path);
  assert.deepEqual(asking, []);
});

test("every question has its words in both languages, and none is left over", () => {
  for (const locale of ["ko", "en"]) {
    const { forGood, ...asked } = words[locale];
    assert.ok(forGood);
    assert.deepEqual(Object.keys(asked).sort(), [...names].sort(), locale);
    for (const [name, { title, action, line1 }] of Object.entries(asked)) {
      assert.match(title, /\?$/, `${locale} ${name}`);
      assert.ok(action, `${locale} ${name}`);
      assert.ok(line1 || QUESTIONS[name] === "forGood", `${locale} ${name} says nothing about what follows`);
    }
  }
});

test("the button names what it does", () => {
  for (const locale of ["ko", "en"])
    for (const name of names) assert.ok(!["확인", "예", "삭제", "OK", "Yes", "Confirm", "Delete"].includes(words[locale][name].action), `${locale} ${name}`);
});

test("the two windows of a deployment, which have more to say, read like the others", () => {
  for (const { deleteTitle, stopTitle, deleteAction, stopButton } of deployments) {
    for (const title of [deleteTitle, stopTitle]) assert.match(title, /“\{name\}”.*\?$/);
    for (const action of [deleteAction, stopButton]) assert.ok(action && !["삭제", "Delete"].includes(action), action);
  }
});

test("the way out of cancelling something is not called cancel", () => {
  for (const [locale, cancel] of [["ko", /취소/], ["en", /cancel/i]])
    for (const name of names)
      if (cancel.test(words[locale][name].action)) assert.ok(words[locale][name].stay && !cancel.test(words[locale][name].stay), `${locale} ${name}`);
});

test("a question is given what its words need", () => {
  for (const name of names) {
    const [, given] = source.match(new RegExp(`^  ${name}: (.*);$`, "m"));
    const fields = [...given.matchAll(/(\w+):/g)].map(([, field]) => field).sort();
    for (const locale of ["ko", "en"]) {
      const used = Object.values(words[locale][name]).flatMap((text) => [...text.matchAll(/\{(\w+)[,}]/g)].map(([, field]) => field));
      assert.deepEqual([...new Set(used)].sort(), fields, `${locale} ${name}`);
    }
  }
});

test("every question is asked somewhere", () => {
  const all = screens.map(([, text]) => text).join("\n");
  assert.deepEqual(names.filter((name) => !new RegExp(`\\bask\\([^)]*"${name}"`).test(all)), []);
});

test("what does not apply this time is not listed", () => {
  const group = { name: "lab", users: 128, limits: "yes" };
  assert.deepEqual(said("ko", "deleteGroup", group), [
    "모델에서 이 그룹이 빠집니다.",
    "사용자 128명의 개인 키 권한에서도 빠집니다.",
    "이 그룹의 예산과 한도도 지워집니다.",
  ]);
  assert.equal(said("ko", "deleteGroup", { ...group, users: 0, limits: "no" }).length, 1);
  assert.equal(said("en", "deleteGroup", { ...group, users: 0, limits: "no" }).length, 1);
  assert.equal(said("ko", "deleteBinding", { count: 0, names: "" }).length, 1);
  assert.equal(said("ko", "deleteBinding", { count: 2, names: "a, b" }).length, 3);
});
