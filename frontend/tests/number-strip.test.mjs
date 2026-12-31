import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { readFile, readdir } from "node:fs/promises";
import { createRequire } from "node:module";
import test from "node:test";
import ts from "typescript";

const require = createRequire(import.meta.url);
const root = new URL("../", import.meta.url);
const read = (path) => readFile(new URL(path, root), "utf8");
const screens = await Promise.all(
  (await readdir(new URL("src/", root), { recursive: true }))
    .filter((path) => path.endsWith(".tsx"))
    .map(async (path) => [path, await read(`src/${path}`)]),
);

/** The HTML of a strip with these cells. */
async function strip(cells) {
  assert.ok(existsSync(new URL("src/components/number-strip.tsx", root)), "there is no strip yet");
  const { outputText } = ts.transpileModule(await read("src/components/number-strip.tsx"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  });
  const exports = {};
  const load = (name) => (name === "@/lib/utils" ? { cn: (...all) => all.filter(Boolean).join(" ") } : require(name));
  new Function("require", "exports", outputText)(load, exports);
  return require("react-dom/server").renderToStaticMarkup(require("react").createElement(exports.NumberStrip, { cells }));
}
const texts = (html, tag) => [...html.matchAll(new RegExp(`<${tag}[^>]*>(.*?)</${tag}>`, "g"))].map(([, inner]) => inner.replace(/<[^>]*>/g, ""));

test("every number is read out with its name", async () => {
  const html = await strip([{ label: "Keys", value: 3 }, { label: "Teams", value: "2" }]);
  assert.match(html, /^<div[^>]*><dl/);
  assert.deepEqual(texts(html, "dt"), ["Keys", "Teams"]);
  assert.deepEqual(texts(html, "dd"), ["3", "2"]);
});

test("a second line is there only when there is something to say", async () => {
  assert.deepEqual(texts(await strip([{ label: "Input", value: "9,812", note: "Cache 7,240" }]), "dd"), ["9,812", "Cache 7,240"]);
  for (const note of [undefined, null, false, ""]) assert.deepEqual(texts(await strip([{ label: "Input", value: "9,812", note }]), "dd"), ["9,812"]);
});

test("a number has a color only while it is a problem", async () => {
  const cell = (tone) => strip([{ label: "Retiring", value: 1, tone }]);
  assert.match(await cell("danger"), /<dd[^>]*text-destructive/);
  assert.match(await cell("warning"), /<dd[^>]*text-amber-/);
  for (const none of [undefined, false]) assert.doesNotMatch(await cell(none), /text-destructive|text-amber-/);
  // A fixed color would also paint a 0.
  const fixed = screens.filter(([, text]) => text.includes("<NumberStrip") && /\btone: "/.test(text)).map(([path]) => path);
  assert.deepEqual(fixed, []);
});

test("no screen builds number cards of its own", () => {
  const others = {
    "app/(app)/admin/deployments/[id]/page.tsx": "the pods of one deployment, next to their pools",
    "app/(app)/announcements/page.tsx": "the field for the title",
    "components/number-strip.tsx": "the strip itself",
    "components/people-limits.tsx": "boxes that filter the list when pressed",
    "components/personal-detail.tsx": "the budget with its bar and when it starts over",
    "components/recipe-kv-capacity.tsx": "results of a calculation",
    "components/recipe-measured-throughput.tsx": "measured values with what they were measured with",
    "components/team-detail.tsx": "the budget with its bar and when it starts over",
  };
  const large = /<(?:div|p|span|dd)\b[^>]*className="[^"]*\btext-(?:lg|xl|2xl|3xl)\b[^"]*\bfont-(?:bold|semibold)\b[^"]*"/g;
  const own = screens.filter(([path, text]) => !(path in others) && text.match(large)).map(([path]) => path);
  assert.deepEqual(own, []);
  // Where a large number stays, it is the one named above and nothing else.
  for (const path of ["components/personal-detail.tsx", "components/team-detail.tsx"]) {
    const [, text] = screens.find(([p]) => p === path);
    assert.equal(text.match(large)?.length, 1, path);
  }
});

test("what was used in total is written once", () => {
  const own = screens.filter(([, text]) => /totals\.api_requests/.test(text) && !/export function UsageTotals/.test(text)).map(([path]) => path);
  assert.deepEqual(own, ["components/usage-calendar.tsx"]);
});

test("the names of the totals are there in both languages", async () => {
  for (const locale of ["ko", "en"]) {
    const { teamDetail } = JSON.parse(await read(`messages/${locale}.json`));
    assert.ok(teamDetail.totalInput, locale);
    assert.match(teamDetail.totalCache ?? "", /\{tokens\}/, locale);
  }
});
