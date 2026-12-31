import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import test from "node:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const root = new URL("../", import.meta.url);
const read = (path) => readFile(new URL(path, root), "utf8");
const paths = (await readdir(new URL("src/", root), { recursive: true })).filter((path) => /\.(tsx?|css)$/.test(path));
const sources = await Promise.all(paths.map(async (path) => [path, await read(`src/${path}`)]));

/** Every element of every screen: where it is, its tag, what is set on it and the pictures its file knows. */
const elements = [];
const strings = [];
for (const [path, source] of sources) {
  if (path.endsWith(".css")) continue;
  const file = ts.createSourceFile(path, source, ts.ScriptTarget.ES2022, true, path.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS);
  const line = (node) => `${path}:${file.getLineAndCharacterOfPosition(node.getStart()).line + 1}`;
  const icons = new Set(["svg", "Icon"]);
  const own = [];
  const visit = (node) => {
    if (ts.isImportDeclaration(node) && node.moduleSpecifier.text === "lucide-react") for (const { name } of node.importClause.namedBindings.elements) icons.add(name.text);
    if (ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node)) {
      const { tagName, attributes } = node.openingElement ?? node;
      const set = Object.fromEntries(attributes.properties.filter(ts.isJsxAttribute).map((x) => [x.name.getText(), x.initializer?.getText() ?? "true"]));
      own.push({ node, set, icons, file, source, path, tag: tagName.getText(), place: line(node), spread: attributes.properties.some(ts.isJsxSpreadAttribute) });
    }
    if (ts.isStringLiteral(node) || ts.isTemplateLiteralToken(node)) strings.push({ node, icons, text: node.text, place: line(node) });
    ts.forEachChild(node, visit);
  };
  visit(file);
  elements.push(...own);
}
const byNode = new Map(elements.map((x) => [x.node, x]));
const above = function* (node) {
  for (let up = node.parent; up; up = up.parent) if (byNode.has(up)) yield byNode.get(up);
};
const within = (one) => elements.filter((x) => x.file === one.file && x !== one && x.node.pos >= one.node.pos && x.node.end <= one.node.end);

/** Whether an element shows words, only pictures, or neither. */
function shows({ node, icons }) {
  let words = false, pictures = false;
  const look = (part) => {
    if (ts.isJsxText(part)) words ||= !!part.text.trim();
    else if (ts.isJsxElement(part) || ts.isJsxFragment(part)) part.children.forEach(look);
    else if (ts.isJsxSelfClosingElement(part) && icons.has(part.tagName.getText())) pictures = true;
    else if (ts.isJsxExpression(part)) [part.expression].filter(Boolean).forEach(look);
    else if (ts.isParenthesizedExpression(part)) look(part.expression);
    else if (ts.isConditionalExpression(part)) [part.whenTrue, part.whenFalse].forEach(look);
    else if (ts.isBinaryExpression(part)) look(part.right);
    else if (part.kind !== ts.SyntaxKind.NullKeyword) words = true;
  };
  if (ts.isJsxElement(node)) node.children.forEach(look);
  return words ? "words" : pictures ? "pictures" : "nothing";
}

test("no text is smaller than 12 pixels", () => {
  const small = sources.flatMap(([path, source]) =>
    [...source.matchAll(/text-\[([\d.]+)(px|rem|em)\]|font-?[sS]ize["']?[:=]\s*[{"']*([\d.]+)(px|rem|em)?/g)]
      .filter(([, a, unit, b, other]) => +(a ?? b) * ((unit ?? other ?? "px") === "px" ? 1 : 16) < 12)
      .map(([text]) => `${path} ${text}`),
  );
  assert.deepEqual(small, []);
});

const PRESSED = new Set(["button", "Button", "BadgeButton", "a", "Link", "summary", "DropdownMenuTrigger", "PopoverTrigger", "DialogTrigger", "TooltipTrigger"]);
const pictureButtons = elements.filter((x) => PRESSED.has(x.tag) && shows(x) === "pictures");
/** A button drawn as a link hands its name and its size on to the link. */
const outer = (one) => {
  const [up] = above(one.node);
  return up?.set.asChild ? up : one;
};

test("a button that is only a picture says what it does", () => {
  assert.ok(pictureButtons.length > 30);
  const silent = pictureButtons.filter((x) => !outer(x).set["aria-label"]);
  assert.deepEqual(silent.map((x) => x.place), []);
});

test("and shows it under the mouse", async () => {
  const require = createRequire(import.meta.url);
  const { outputText } = ts.transpileModule(await read("src/components/ui/button.tsx"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  });
  const made = {};
  new Function("require", "exports", outputText)((name) => (name === "@/lib/utils" ? { cn: (...x) => x.join(" ") } : require(name)), made);
  const drawn = (set, inside = "") => renderToStaticMarkup(React.createElement(made.Button, set, inside));
  assert.match(drawn({ size: "icon-xs", "aria-label": "Delete" }), /title="Delete"/);
  assert.match(drawn({ size: "icon", "aria-label": "Edit", asChild: true }, React.createElement("a", { href: "/" })), /<a [^>]*title="Edit"/);
  assert.match(drawn({ size: "icon", "aria-label": "Delete the key", title: "Delete" }), /title="Delete"/);
  assert.doesNotMatch(drawn({ size: "sm", "aria-label": "Review A" }, "Review"), /title=/);

  const bare = pictureButtons.map(outer).filter((x) => !x.set.title && x.tag !== "BadgeButton" && !(x.tag === "Button" && /"icon/.test(x.set.size ?? "")));
  assert.deepEqual(bare.map((x) => x.place), []);
});

test("and is at least 24 pixels wide and high", () => {
  const number = (one, name) => +((one.set.className ?? "").match(new RegExp(`(?<![\\w:-])${name}-([\\d.]+)(?![\\w./])`))?.[1] ?? NaN);
  const large = (one) => {
    const size = number(one, "size");
    if (size || /Button$/.test(one.tag)) return !(size < 6);
    const [picture] = within(one);
    return (number(picture, "size") || 6) + 2 * (number(one, "p") || 0) >= 6;
  };
  assert.deepEqual(pictureButtons.map(outer).filter((x) => !large(x)).map((x) => x.place), []);
});

const FIELDS = new Set(["input", "Input", "SearchInput", "select", "textarea", "Textarea", "FormSelect", "SelectTrigger", "Checkbox", "Switch", "Area"]);
const isField = ({ tag, set }) => FIELDS.has(tag) && !set["aria-hidden"] && !["hidden", "file"].includes(set.type?.replace(/"/g, ""));
/** `Field` is a label around its content only where its file draws it so. */
const holds = ({ tag, source }) => /^[lL]abel$/.test(tag) || (tag === "Field" && /function Field\([^]*?return <label /.test(source));

test("every field has a name", () => {
  const nameless = elements.filter((x) => {
    if (!isField(x) || x.path.startsWith("components/ui/") || x.path === "components/search-input.tsx") return false;
    if (x.set["aria-label"] || x.set["aria-labelledby"] || x.spread || [...above(x.node)].some(holds)) return false;
    const id = x.set.id;
    // `Area` and the other parts that take their id from outside are named where they are used.
    return !id || !(id === "{id}" || elements.some((y) => y.file === x.file && (y.set.htmlFor === id || (y.tag === "Field" && y.set.id?.includes(id.slice(1, -1))))));
  });
  assert.deepEqual(nameless.map((x) => `${x.place} <${x.tag}>`), []);
});

test("a label finds its own field where a form can be open more than once", async () => {
  // Several price rules can be edited at the same time: a fixed id would lead every label to the first of them.
  assert.doesNotMatch(await read("src/components/model-cost-schedule-section.tsx"), /htmlFor="/);
});

test("what opens with the mouse opens with the keyboard", () => {
  const mouseOnly = elements.filter((x) => {
    if (!/^(TableRow|TableCell|tr|td|li|div|span|p|Card|Badge)$/.test(x.tag) || !x.set.onClick || x.set.role) return false;
    if (/^\{\(?(e|event)\)? => (e|event)\.stopPropagation\(\)\}$/.test(x.set.onClick)) return false;
    // A row that leads to another page has a link to it, one that opens has a button.
    const leads = /router\.push|location/.test(x.set.onClick);
    return !within(x).some((y) => (leads ? ["a", "Link"].includes(y.tag) : y.tag === "RowArrow" || (/^[bB]utton$/.test(y.tag) && y.set["aria-expanded"])));
  });
  assert.deepEqual(mouseOnly.map((x) => x.place), []);
});

/** The colors of Tailwind and of the two themes as linear light. */
const theme = await read("node_modules/tailwindcss/theme.css");
const css = await read("src/app/globals.css");
function oklch(lightness, chroma, hue) {
  const a = chroma * Math.cos((hue * Math.PI) / 180), b = chroma * Math.sin((hue * Math.PI) / 180);
  const l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s, -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s]
    .map((x) => Math.min(1, Math.max(0, x)));
}
const paint = (name) => {
  const found = theme.match(new RegExp(`--color-${name}: oklch\\(([\\d.]+)% ([\\d.]+) ([\\d.]+)\\);`));
  return oklch(found[1] / 100, +found[2], +found[3]);
};
const token = (selector, name) => {
  const block = css.match(new RegExp(`^${selector} \\{([^}]*)\\}`, "m"))[1];
  return oklch(...block.match(new RegExp(`--${name}: oklch\\(([\\d.]+) ([\\d.]+) ([\\d.]+)\\);`)).slice(1).map(Number));
};
const encode = (x) => (x <= 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055);
const decode = (x) => (x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
const over = (top, ground, share) => top.map((x, i) => decode(share * encode(x) + (1 - share) * encode(ground[i])));
const light = ([r, g, b]) => 0.2126 * r + 0.7152 * g + 0.0722 * b;
const contrast = (x, y) => (Math.max(light(x), light(y)) + 0.05) / (Math.min(light(x), light(y)) + 0.05);

test("gray text can be read on white and on gray", () => {
  for (const selector of [":root", "\\.dark"])
    for (const ground of ["background", "card", "muted", "secondary", "accent"]) {
      const value = contrast(token(selector, "muted-foreground"), token(selector, ground));
      assert.ok(value >= 4.5, `${selector} on ${ground}: ${value.toFixed(2)}`);
    }
});

/** Pages lie on a hair of gray (`bg-muted/30` in the layout), not on white. */
const page = (selector) => over(token(selector, "muted"), token(selector, "background"), 0.3);

test("gray text can be read on the pale yellow of a notice, and is not set on a changed line", async () => {
  for (const selector of [":root", "\\.dark"]) {
    const value = contrast(token(selector, "muted-foreground"), over(paint("amber-500"), page(selector), 0.1));
    assert.ok(value >= 4.5, `${selector}: ${value.toFixed(2)}`);
  }
  assert.doesNotMatch(await read("src/components/manifest-diff-view.tsx"), /select-none[^"]*text-muted-foreground/);
});

test("red text can be read on the page and on the pale red of an error box", () => {
  for (const selector of [":root", "\\.dark"])
    for (const share of [0, 0.05, 0.1]) {
      const red = token(selector, "destructive");
      const value = contrast(red, over(red, page(selector), share));
      assert.ok(value >= 4.5, `${selector} on ${share * 100} %: ${value.toFixed(2)}`);
    }
});

/** The class names of a picture. A picture beside a text may be paler than the text. */
const ofPicture = ({ node }) => {
  for (let up = node.parent; up; up = up.parent) {
    if (ts.isJsxAttribute(up)) {
      const drawn = up.parent.parent, one = byNode.get(drawn) ?? byNode.get(drawn.parent);
      return up.name.getText() === "className" && one.icons.has(one.tag);
    }
    if (ts.isStatement(up)) return false;
  }
  return false;
};

test("colored text can be read in both themes", () => {
  const COLOR = /(?<![\w-])((?:[a-z-]+:)*)(text|bg)-((?:[a-z]+)-(?:\d+))(?:\/(\d+))?(?![\w-])/g;
  const card = { "": token(":root", "card"), "dark:": token("\\.dark", "card") };
  const faint = [];
  for (const one of strings) {
    if (!/(?<![\w-])text-[a-z]+-\d/.test(one.text) || /prose/.test(one.text) || ofPicture(one)) continue;
    if (one.place.startsWith("components/routing-graph.tsx")) continue; // The colors of its pictures.
    const parts = [...one.text.matchAll(COLOR)].map(([, when, kind, name, share]) => ({ when, kind, name, share: share ? share / 100 : 1 }));
    const pick = (kind, when) => parts.findLast((x) => x.kind === kind && x.when === when);
    for (const when of ["", "dark:"]) {
      const text = pick("text", when) ?? pick("text", ""), ground = pick("bg", when) ?? pick("bg", "");
      const value = contrast(paint(text.name), ground ? over(paint(ground.name), card[when], ground.share) : card[when]);
      if (+value.toFixed(2) < 4.5) faint.push(`${one.place} ${when}${text.name} ${value.toFixed(2)}`);
    }
  }
  assert.deepEqual(faint, []);
});

test("gray text is not made paler", () => {
  const paler = strings.filter((x) => /(?<![\w-])(placeholder:)?text-muted-foreground\/\d/.test(x.text) && !ofPicture(x));
  assert.deepEqual(paler.map((x) => x.place), []);
});

test("the name of a field is not cut", () => {
  const cut = elements.filter((x) => /^[lL]abel$/.test(x.tag) && /(?<![\w:-])(truncate|line-clamp-\d)(?![\w-])/.test(x.set.className ?? ""));
  assert.deepEqual(cut.map((x) => x.place), []);
});
