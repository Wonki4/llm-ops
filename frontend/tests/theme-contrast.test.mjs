import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { test } from "node:test";

const css = await readFile(new URL("../src/app/globals.css", import.meta.url), "utf8");

/** The gray and green tokens of one theme as linear RGB. */
function tokens(selector) {
  const block = css.match(new RegExp(`^${selector} \\{([^}]*)\\}`, "m"))[1];
  return Object.fromEntries([...block.matchAll(/--([\w-]+): oklch\(([\d.]+) ([\d.]+) ([\d.]+)\);/g)].map(([, name, l, c, h]) => [name, rgb(+l, +c, +h)]));
}
function rgb(lightness, chroma, hue) {
  const a = chroma * Math.cos((hue * Math.PI) / 180);
  const b = chroma * Math.sin((hue * Math.PI) / 180);
  const l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ].map((x) => Math.min(1, Math.max(0, x)));
}
const encode = (x) => (x <= 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055);
const decode = (x) => (x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
const over = (top, ground, share) => top.map((x, i) => decode(share * encode(x) + (1 - share) * encode(ground[i])));
const light = ([r, g, b]) => 0.2126 * r + 0.7152 * g + 0.0722 * b;
const contrast = (x, y) => (Math.max(light(x), light(y)) + 0.05) / (Math.min(light(x), light(y)) + 0.05);

for (const [theme, selector] of [["light", ":root"], ["dark", "\\.dark"]]) {
  test(`texts in the main color can be read in the ${theme} theme`, () => {
    const { primary, sidebar, background, "primary-foreground": onPrimary } = tokens(selector);
    const pairs = {
      "a button": contrast(onPrimary, primary),
      "a link on a page": contrast(primary, background),
      "a link in the menu": contrast(primary, sidebar),
      "the chosen entry of the menu": contrast(primary, over(primary, sidebar, 0.1)),
    };
    for (const [what, value] of Object.entries(pairs)) assert.ok(value >= 4.5, `${what}: ${value.toFixed(2)}`);
  });
}

test("white text on a painted button can be read", async () => {
  const theme = await readFile(new URL("../node_modules/tailwindcss/theme.css", import.meta.url), "utf8");
  const paint = (name) => rgb(...theme.match(new RegExp(`--color-${name}: oklch\\(([\\d.]+)% ([\\d.]+) ([\\d.]+)\\);`)).slice(1).map((x, i) => (i ? +x : x / 100)));
  const src = new URL("../src/", import.meta.url);
  let seen = 0;
  for (const file of (await readdir(src, { recursive: true })).filter((name) => name.endsWith(".tsx"))) {
    const code = await readFile(new URL(file, src), "utf8");
    for (const [classes] of code.matchAll(/"[^"\n]*\btext-white\b[^"\n]*"/g)) {
      for (const [, name] of classes.matchAll(/(?<![\w-])(?:hover:)?bg-([a-z]+-\d+)(?![\w/])/g)) {
        const value = contrast([1, 1, 1], paint(name));
        assert.ok(value >= 4.5, `${file}: ${name} ${value.toFixed(2)}`);
        seen += 1;
      }
    }
  }
  assert.ok(seen > 0);
});
