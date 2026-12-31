import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { readFile, readdir } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

process.env.TZ = "Asia/Seoul";

const root = new URL("../", import.meta.url);
const read = (path) => readFile(new URL(path, root), "utf8");
const sources = await Promise.all(
  (await readdir(new URL("src/", root), { recursive: true }))
    .filter((path) => /\.tsx?$/.test(path))
    .map(async (path) => [path, await read(`src/${path}`)]),
);
const flat = (texts, before = "") =>
  Object.entries(texts).flatMap(([key, text]) => (typeof text === "string" ? [[before + key, text]] : flat(text, `${before}${key}.`)));
const ko = flat(JSON.parse(await read("messages/ko.json")));
const en = flat(JSON.parse(await read("messages/en.json")));

async function format() {
  assert.ok(existsSync(new URL("src/lib/format.ts", root)), "there is no common form yet");
  const { outputText } = ts.transpileModule(await read("src/lib/format.ts"), {
    compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
  });
  return import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);
}

/** Every piece of text in the code that can reach the screen: [file:line, text, what it stands in]. */
function printed() {
  const found = [];
  for (const [path, source] of sources) {
    const file = ts.createSourceFile(path, source, ts.ScriptTarget.ES2022, true, path.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
    const visit = (node) => {
      const text = ts.isJsxText(node) || ts.isStringLiteral(node) || ts.isTemplateLiteralToken(node) ? node.text : null;
      if (text?.trim()) found.push([`${path}:${file.getLineAndCharacterOfPosition(node.getStart()).line + 1}`, text, node]);
      ts.forEachChild(node, visit);
    };
    visit(file);
  }
  return found;
}
const literals = printed();
const at = (rows) => rows.map(([place, text]) => `${place} ${text.trim()}`);

test("a day, a minute and a second are written in one way, in the time of the viewer", async () => {
  const { day, minute, second } = await format();
  assert.equal(day("2026-12-31T04:06:44Z"), "2026-12-31");
  assert.equal(minute("2026-12-31T04:06:44Z"), "2026-12-31 13:06");
  assert.equal(second("2026-12-31T04:06:44+00:00"), "2026-12-31 13:06:44");
  // Past midnight in Seoul it is the next day, and midnight is 00 and not 24.
  assert.equal(minute("2026-12-31T15:05:00Z"), "2027-01-01 00:05");
  assert.equal(minute(Date.UTC(2026, 0, 2, 3, 4)), "2026-01-02 12:04");
});

test("a time without a zone is one of the server, in UTC", async () => {
  const { day, minute } = await format();
  assert.equal(minute("2026-12-31T04:06:44.123456"), "2026-12-31 13:06");
  assert.equal(day("2026-12-31T20:00:00"), "2027-01-01");
});

test("a day of the calendar stays that day", async () => {
  const { day, minute } = await format();
  assert.equal(day("2026-01-15"), "2026-01-15");
  assert.equal(minute("2026-01-15"), "2026-01-15");
});

test("no time and an unreadable one are a hyphen", async () => {
  const { day, minute, second } = await format();
  for (const nothing of [null, undefined, "", "soon"]) assert.deepEqual([day(nothing), minute(nothing), second(nothing)], ["-", "-", "-"]);
});

test("how long something took is said in the words of the language", async () => {
  const { elapsed } = await format();
  assert.equal(elapsed(200, "ko-KR"), "3분 20초");
  assert.equal(elapsed(200, "en-US"), "3m 20s");
  assert.equal(elapsed(0, "ko-KR"), "0초");
  assert.equal(elapsed(59.6, "ko-KR"), "1분");
  assert.equal(elapsed(3720, "ko-KR"), "1시간 2분");
  assert.equal(elapsed(90061, "ko-KR"), "1일 1시간 1분 1초");
});

test("a cycle of LiteLLM is said in the words of the language", async () => {
  const { cycle } = await format();
  assert.equal(cycle("30d", "ko-KR"), "30일");
  assert.equal(cycle("30d", "en-US"), "30d");
  assert.equal(cycle("12h", "ko-KR"), "12시간");
  // What is not a number and one of these units stays as it is.
  assert.equal(cycle("1mo", "ko-KR"), "1mo");
  assert.equal(cycle(null, "ko-KR"), "-");
});

// In words: sentences, calendars and the axes of charts.
const IN_WORDS = [
  "components/budget-period.tsx", "app/(app)/models/calendar/page.tsx", "components/usage-calendar.tsx", "components/model-capacity.tsx",
  "components/model-input-rules.tsx", "components/model-live-latency.tsx", "components/model-board/words.tsx",
];

test("no screen writes a date in its own way", () => {
  const own = /toLocale(Date|Time)String\(|dateStyle|(new Date|parseServerDate)\([^\n]*?\)\s*\.toLocaleString\(/;
  const found = sources.filter(([path, source]) => path !== "lib/format.ts" && !IN_WORDS.includes(path) && own.test(source));
  assert.deepEqual(found.map(([path]) => path), []);
});

test("a time of day has 24 hours everywhere", () => {
  const found = sources.flatMap(([path, source]) =>
    source.split("\n").filter((line) => /hour12|hour: "2-digit"/.test(line) && !/hourCycle: "h23"/.test(line)).map((line) => `${path} ${line.trim()}`));
  assert.deepEqual(found, []);
});

test("no screen writes an amount of money in its own way", () => {
  const dollar = literals.filter(([place, text, node]) => {
    if (place.startsWith("lib/model-budgets.ts") || !text.endsWith("$")) return false;
    if (ts.isTemplateHead(node) || ts.isTemplateMiddle(node)) return true;
    if (!ts.isJsxText(node)) return false;
    const { children } = node.parent;
    const next = children[children.indexOf(node) + 1];
    return !!next && ts.isJsxExpression(next);
  });
  assert.deepEqual(at(dollar), []);
});

test("what has no value is a hyphen", () => {
  const long = literals.filter(([, text, node]) => {
    if (ts.isTemplateHead(node)) return /^[—–]/.test(text);
    if (ts.isJsxText(node)) return /^[—–]$/.test(text.trim()) && node.parent.children.length === 1;
    return (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) && /^[—–]$/.test(text);
  });
  assert.deepEqual(at(long), []);
});

test("Korean stands in the texts and not in the code", () => {
  assert.deepEqual(at(literals.filter(([place, text]) => /[가-힣]/.test(text) && !place.startsWith("components/language-switcher.tsx"))), []);
});

// Names of things and words of the trade. All capitals (GPU, TPM) are fine without being listed.
const NAMES = ["LLM Ops", "Ingress", "Beta", "API Base URL", "KV / block", "tok/s", "Markdown", "nodeSelector", "tolerations", "resources", "targetPort", "max-model-len / max-num-seqs"];

test("a heading or label is a text and not an English word in the code", () => {
  const found = literals.filter(([place, text, node]) => {
    if (!place.includes(".tsx")) return false;
    const words = text.trim();
    if (!/^[A-Za-z][A-Za-z /()-]*$/.test(words) || !/[a-z]/.test(words) || NAMES.includes(words)) return false;
    if (ts.isJsxText(node)) return !["code", "kbd"].includes(node.parent.openingElement?.tagName.getText());
    const name = ts.isJsxAttribute(node.parent) || ts.isPropertyAssignment(node.parent) ? node.parent.name.getText() : "";
    // A camelCase word is the name of a text, which the screen looks up.
    return ["label", "aria-label", "title"].includes(name) && !/^[a-z]+[A-Z]/.test(words);
  });
  // The names of the languages are each in their own language.
  assert.deepEqual(at(found.filter(([place]) => !place.startsWith("components/language-switcher.tsx"))), []);
});

test("one thing has one name in Korean", () => {
  const old = {
    "규칙": /룰/,
    "배포": /디플로이먼트/,
    "팀원": /멤버(?!십)/,
    "파드": /\bPods?\b/,
    "접근 그룹": /액세스 그룹/,
    "요금": /단가|가격/,
    "입력, 출력, 캐시 읽기": /\b(Input|Output|Cache Read)\b/,
    "토큰": /\btok\b(?!\/s)|(?<!\{)\btokens\b/,
    "컨텍스트": /^Context/,
    "예산 ID": /Budget/,
  };
  for (const [name, word] of Object.entries(old)) {
    assert.deepEqual(ko.filter(([key, text]) => word.test(text) && key !== "settings.clusters.context").map(([key, text]) => `${key}: ${text}`), [], `${name} is the word`);
  }
});

test("the particle fits the word before it", () => {
  const wrong = /(팀원|규칙|사용액|요금|토큰|접근 그룹)(가|를|는|와)(?![가-힣])|(팀원|규칙|사용액|요금|토큰|접근 그룹)로(?![가-힣])|(배포|파드)(이|을|은|과|으로)(?![가-힣])/;
  assert.deepEqual(ko.filter(([, text]) => wrong.test(text)).map(([key, text]) => `${key}: ${text}`), []);
});

test("a column of money is not called usage", () => {
  const columns = ["adminUsers.colUsage", "adminUsers.statTotalUsage", "budgets.colUsage", "adminUsage.colUsage", "teamDetail.colUsage"];
  const [korean, english] = [Object.fromEntries(ko), Object.fromEntries(en)];
  for (const key of columns) {
    assert.match(korean[key], /사용액$/, key);
    assert.match(english[key], /[Ss]pend$/, key);
  }
});

test("requests are counted in 건", () => {
  const korean = Object.fromEntries(ko);
  for (const key of ["requests.countSummary", "adminRequests.countSummary"]) assert.match(korean[key], /건$/, key);
});

test("every Korean sentence is in the same tone", () => {
  assert.deepEqual(ko.filter(([, text]) => /(어|아|않|해|돼|예|네|에|게|래|줘)요(?=[.!?,()\s]|$)/.test(text)).map(([key, text]) => `${key}: ${text}`), []);
});

test("both languages have the same texts", () => {
  assert.deepEqual(ko.map(([key]) => key), en.map(([key]) => key));
});

test("a count that can pass a thousand has commas", () => {
  const keys = ["budgets.countUnit", "budgets.pagination", "adminUsers.countUnit", "adminUsers.pagination", "adminUsage.pagination", "requests.countSummary", "adminRequests.countSummary", "teamDetail.pagination"];
  for (const texts of [ko, en]) {
    const text = Object.fromEntries(texts);
    for (const key of keys) assert.deepEqual(text[key].match(/\{(\w+)\}/g), null, `${key}: ${text[key]}`);
  }
  const fixed = sources.filter(([, source]) => /toFixed\(1\)\}? ?(\+ ")? ?(tok\/s|ms)/.test(source));
  assert.deepEqual(fixed.map(([path]) => path), []);
});
