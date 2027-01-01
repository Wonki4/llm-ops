import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import test from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const require = createRequire(import.meta.url);
const root = new URL("../", import.meta.url);
const read = (path) => readFile(new URL(path, root), "utf8");
const screens = new Map(
  await Promise.all(
    (await readdir(new URL("src/", root), { recursive: true })).filter((path) => path.endsWith(".tsx")).map(async (path) => [path, await read(`src/${path}`)]),
  ),
);
const messages = Object.fromEntries(await Promise.all(["ko", "en"].map(async (locale) => [locale, JSON.parse(await read(`messages/${locale}.json`))])));

const compile = (source, jsx) =>
  ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: jsx && ts.JsxEmit.ReactJSX } }).outputText;
function run(source, load = require) {
  const made = {};
  new Function("require", "exports", source)(load, made);
  return made;
}
const { navigation } = run(compile(await read("src/lib/navigation.ts")));

const HEAD = "components/page-head.tsx";
/** The HTML of a head. */
function head(set, locale = "ko", part = "PageHead") {
  assert.ok(screens.has(HEAD), "there is no head yet");
  const load = (name) => {
    if (name === "@/lib/utils") return { cn: (...all) => all.filter(Boolean).join(" ") };
    if (name === "@/lib/navigation") return { navigation };
    if (name === "@/components/page-tabs") return run(compile(screens.get("components/page-tabs.tsx"), true), load);
    if (name === "next/link") return { __esModule: true, default: "a" };
    if (name === "next/navigation") return {};
    if (name === "next-intl") return { useTranslations: (group) => (key) => messages[locale][group][key] ?? assert.fail(`no text ${group}.${key}`) };
    return require(name);
  };
  return renderToStaticMarkup(React.createElement(run(compile(screens.get(HEAD), true), load)[part], set));
}
const bare = (html) => html.replace(/<[^>]*>/g, "").replaceAll("&amp;", "&");
const between = (html, tag) => bare(html.match(new RegExp(`<${tag}[ >].*?</${tag}>`))?.[0] ?? "");

test("a page of the menu is called what the menu calls it", () => {
  for (const locale of ["ko", "en"])
    for (const { key } of navigation) {
      const html = head({ menu: key }, locale);
      assert.equal(between(html, "h1"), messages[locale].sidebar[key]);
      assert.equal(between(html, "title"), `${messages[locale].sidebar[key]} · LLM Ops`);
      assert.doesNotMatch(html, /<a /);
    }
});

test("a page further inside says above its title what it belongs to", () => {
  const html = head({ title: "glm-5.2", back: { menu: "adminDeployments" } });
  assert.match(html, /<a [^>]*href="\/admin\/deployments"/);
  assert.equal(between(html, "a"), "배포");
  assert.ok(html.indexOf("<a ") < html.indexOf("<h1"));
  assert.equal(between(html, "title"), "glm-5.2 · 배포 · LLM Ops");

  const tab = head({ title: "weights", back: { menu: "infrastructure", href: "/admin/infrastructure?tab=storages" } }, "en");
  assert.match(tab, /<a [^>]*href="\/admin\/infrastructure\?tab=storages"/);
  assert.equal(between(tab, "a"), "Cluster management");

  const inner = head({ title: "다시 적용", back: { title: "glm-5.2", href: "/admin/deployments/d1" } });
  assert.match(inner, /<a [^>]*href="\/admin\/deployments\/d1"/);
  assert.equal(between(inner, "title"), "다시 적용 · glm-5.2 · LLM Ops");
});

test("tabs stand under the title and tell which one is open", () => {
  const tabs = [
    { id: "limits", label: "예산·한도", href: "?tab=limits" },
    { id: "usage", label: "사용량", href: "?tab=usage" },
  ];
  const html = head({ menu: "adminFinance", tabs, tab: "usage" });
  assert.ok(html.indexOf("<h1") < html.indexOf("<nav"));
  assert.match(html, /<nav aria-label="예산·사용량"/);
  assert.equal(bare(html.match(/<a [^>]*aria-current="page"[^>]*>.*?<\/a>/)[0]), "사용량");
  assert.doesNotMatch(head({ menu: "adminFinance" }), /<nav/);
});

/** Every element of every screen with what is set on it. */
const elements = [...screens].flatMap(([path, source]) => {
  const file = ts.createSourceFile(path, source, ts.ScriptTarget.ES2022, true, ts.ScriptKind.TSX);
  const own = [];
  const visit = (node) => {
    if (ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node)) {
      const { tagName, attributes } = node.openingElement ?? node;
      const set = Object.fromEntries(attributes.properties.filter(ts.isJsxAttribute).map((x) => [x.name.getText(), x.initializer?.getText() ?? "true"]));
      own.push({ node, path, set, tag: tagName.getText(), place: `${path}:${file.getLineAndCharacterOfPosition(node.getStart()).line + 1}` });
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
  return own;
});
const byNode = new Map(elements.map((x) => [x.node, x]));
const above = (node) => {
  const all = [];
  for (let up = node.parent; up; up = up.parent) if (byNode.has(up)) all.push(byNode.get(up));
  return all;
};
const places = (found) => found.map((x) => x.place);

test("only the head writes a title", () => {
  assert.deepEqual(places(elements.filter((x) => x.tag === "h1" && ![HEAD, "app/login/page.tsx"].includes(x.path))), []);
});

/** A page with the parts of the portal it is made of. */
const parts = (path) => [path, ...[...screens.get(path).matchAll(/from "@\/(components\/[\w/-]+)"/g)].map(([, part]) => `${part}.tsx`).filter((part) => screens.has(part))];
const heads = (path) => elements.filter((x) => x.tag === "PageHead" && parts(path).includes(x.path));
const pages = [...screens.keys()].filter((path) => /^app\/\(app\)\/.*page\.tsx$/.test(path));
/** Old addresses that only lead on to the page of today. */
const leadsOn = (path) =>
  /redirect\(|Redirect /.test(screens.get(path)) && elements.every((x) => x.path !== path || /^(Suspense|LegacyRedirect|Redirect)$/.test(x.tag) || x.set["aria-busy"]);

test("every page has a head", () => {
  assert.ok(pages.length > 40);
  assert.deepEqual(pages.filter((path) => !leadsOn(path) && !heads(path).length), []);
});

test("the head of a page in the menu carries its own name", () => {
  const wrong = navigation.filter(({ key, href }) => !heads(`app/(app)${href}/page.tsx`).some((x) => x.set.menu === `"${key}"`));
  assert.deepEqual(wrong.map((x) => x.href), []);
});

test("the way back is drawn by the head alone", () => {
  const own = elements.filter((x) => x.path !== HEAD && x.tag === "ArrowLeft" && above(x.node).some((up) => up.tag === "Link"));
  const written = elements.filter((x) => x.path !== HEAD && x.tag === "Link" && /^<Link[^]*?>\s*←/.test(x.node.getText()));
  assert.deepEqual(places([...own, ...written]), []);
});

test("the tabs of a page belong to its head", () => {
  const others = {
    "app/(app)/admin/access-groups/page.tsx": "the card of one group beside the list of groups",
  };
  assert.deepEqual(places(elements.filter((x) => x.tag === "PageTabs" && x.path !== HEAD && !(x.path in others))), []);
  const switches = {
    "app/(app)/admin/deployments/[id]/reapply/page.tsx": "the files that change",
    "app/(app)/admin/llmd/page.tsx": "stacks or releases, inside one of the tabs",
    "app/(app)/requests/page.tsx": "a filter of the list",
    "components/default-limits.tsx": "for whom the values are",
    "components/serving-recipe-form.tsx": "the parts of a form",
    "components/team-boost-history.tsx": "a filter of the list",
  };
  assert.deepEqual(places(elements.filter((x) => x.tag === "TabsList" && !(x.path in switches))), []);
});

test("every head starts at the same place", () => {
  const moved = elements.filter((x) => x.tag === "PageHead" && above(x.node).some((up) => /(?<![\w-])(mx-auto|(lg:|md:|sm:)?-?[pm][tylx]?-\d)/.test(up.set.className ?? "")));
  assert.deepEqual(places(moved), []);
});

test("there is a page behind every way back", () => {
  const keys = new Set(navigation.map((x) => x.key));
  const unknown = elements.filter((x) => /^Page(Head|Error)$/.test(x.tag) && [...`${x.set.back} menu: ${x.set.menu}`.matchAll(/menu: "(\w+)"/g)].some(([, key]) => !keys.has(key)));
  assert.deepEqual(places(unknown), []);
});

test("a page that could not be read keeps its head", () => {
  const html = head({ back: { menu: "adminTeams" }, message: "timeout" }, "ko", "PageError");
  assert.equal(between(html, "a"), "팀");
  assert.equal(between(html, "title"), "불러오지 못했습니다 · 팀 · LLM Ops");
  assert.match(html, /role="alert"[^>]*>timeout</);

  const bareLines = [];
  for (const [path, source] of screens) {
    const functions = new Map();
    const file = ts.createSourceFile(path, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
    for (const node of file.statements) if (ts.isFunctionDeclaration(node)) functions.set(node.name?.text ?? "", node);
    const drawn = (node, found = []) => {
      if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) found.push(node.tagName.getText());
      ts.forEachChild(node, (x) => void drawn(x, found));
      return found;
    };
    const hasHead = (name, seen = new Set()) => {
      if (seen.has(name) || path === HEAD) return false;
      seen.add(name);
      return drawn(functions.get(name)).some((tag) => tag === "PageHead" || (functions.has(tag) && hasHead(tag, seen)));
    };
    const returns = (node) => {
      if (ts.isReturnStatement(node) && node.expression) {
        let it = node.expression;
        while (ts.isParenthesizedExpression(it)) it = it.expression;
        const open = ts.isJsxElement(it) ? it.openingElement : null;
        if (open?.tagName.getText() === "p" && !open.attributes.getText().includes("aria-busy")) bareLines.push(`${path}:${file.getLineAndCharacterOfPosition(node.getStart()).line + 1}`);
      }
      ts.forEachChild(node, (x) => void (ts.isFunctionLike(x) || returns(x)));
    };
    for (const [name, node] of functions) if (hasHead(name)) ts.forEachChild(node.body, returns);
  }
  assert.deepEqual(bareLines, []);
});

test("the name of the portal never covers the name of a page", async () => {
  // The browser shows the first title, and React puts each new one in front. So the plain one has to be drawn before the page,
  // and not by Next, which adds its own when the page is there already.
  const layout = await read("src/app/layout.tsx");
  assert.doesNotMatch(layout, /\btitle:/);
  assert.match(layout, /<title>LLM Ops<\/title>[^]*\{children\}/);
});
