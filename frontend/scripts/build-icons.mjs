// Draws the LLM Ops mark and writes every file that shows it:
//   src/lib/logo-shapes.json  the mark on the screens (components/logo.tsx)
//   src/app/icon.svg          the tab icon, dark on a light tab and light on a dark one
//   src/app/favicon.ico       16, 32 and 48 px for a browser that takes no SVG icon
//   src/app/apple-icon.png    180 px for a phone's home screen
// Run `node scripts/build-icons.mjs` after a change here, or to --foreground or --primary in
// src/app/globals.css, and commit what it writes.
// It needs nothing installed: the PNG and ICO files are put together by hand.
import { readFile, writeFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { deflateSync } from "node:zlib";

/** The corner of each L in degrees. 90 is a plain L; below it both strokes lean in by the same amount. */
const ANGLE = 60;

/** Two L's, one inside the other, and the square in the corner they leave open. An 18 by 18 grid, y upward. */
const OUTER = [[0, 0], [18, 0], [18, 3.5], [3.5, 3.5], [3.5, 18], [0, 18]];
const INNER = [[6.5, 6.5], [18, 6.5], [18, 10], [10, 10], [10, 18], [6.5, 18]];
const DOT = [[13, 13], [18, 13], [18, 18], [13, 18]];

/** The strokes have the color of the text and the square the primary color, as the screens set them. */
const css = await readFile(new URL("../src/app/globals.css", import.meta.url), "utf8");
const INK = token("foreground");
const PRIMARY = token("primary");
const WHITE = [255, 255, 255];

/** A color of globals.css for the light and the dark theme: the light theme sets it first. */
function token(name) {
  const found = [...css.matchAll(new RegExp(`--${name}: oklch\\(([\\d.]+) ([\\d.]+) ([\\d.]+)\\)`, "g"))];
  if (found.length !== 2) throw new Error(`globals.css should set --${name} twice as oklch(l c h), found ${found.length}`);
  const [light, dark] = found.map(([, ...parts]) => oklch(...parts.map(Number)));
  return { light, dark };
}

function oklch(lightness, chroma, hue) {
  const a = chroma * Math.cos((hue * Math.PI) / 180);
  const b = chroma * Math.sin((hue * Math.PI) / 180);
  const l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3;
  const linear = [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ];
  return linear.map((x) => {
    const value = x <= 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055;
    return Math.round(255 * Math.min(1, Math.max(0, value)));
  });
}

const hex = (color) => `#${color.map((x) => x.toString(16).padStart(2, "0")).join("")}`;

/** The three shapes in a 24 by 24 box, y downward, with `pad` left free on every side. */
function mark(pad) {
  const lean = ((90 - ANGLE) * Math.PI) / 360;
  const leaned = [OUTER, INNER, DOT].map((shape) =>
    shape.map(([x, y]) => [x * Math.cos(lean) + y * Math.sin(lean), x * Math.sin(lean) + y * Math.cos(lean)]));
  const all = leaned.flat();
  const [left, right] = [Math.min(...all.map(([x]) => x)), Math.max(...all.map(([x]) => x))];
  const [bottom, top] = [Math.min(...all.map(([, y]) => y)), Math.max(...all.map(([, y]) => y))];
  const scale = (24 - 2 * pad) / Math.max(right - left, top - bottom);
  const [dx, dy] = [(24 - (right - left) * scale) / 2, (24 - (top - bottom) * scale) / 2];
  const [outer, inner, dot] = leaned.map((shape) =>
    shape.map(([x, y]) => [dx + (x - left) * scale, 24 - dy - (y - bottom) * scale]));
  return { outer, inner, dot };
}

const points = (shape) => shape.map(([x, y]) => `${Number(x.toFixed(2))},${Number(y.toFixed(2))}`).join(" ");

/** The mark edge to edge, for the screens: they give it its size and its colors. */
export function shapes() {
  const { outer, inner, dot } = mark(0);
  return { viewBox: "0 0 24 24", outer: points(outer), inner: points(inner), dot: points(dot) };
}

/** The tab icon. It follows the color scheme of the browser, which can differ from the theme chosen in the portal. */
export function iconSvg() {
  const { outer, inner, dot } = mark(2);
  return [
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">`,
    `  <style>`,
    `    .ink { fill: ${hex(INK.light)} }`,
    `    .dot { fill: ${hex(PRIMARY.light)} }`,
    `    @media (prefers-color-scheme: dark) {`,
    `      .ink { fill: ${hex(INK.dark)} }`,
    `      .dot { fill: ${hex(PRIMARY.dark)} }`,
    `    }`,
    `  </style>`,
    `  <polygon class="ink" points="${points(outer)}"/>`,
    `  <polygon class="ink" points="${points(inner)}"/>`,
    `  <polygon class="dot" points="${points(dot)}"/>`,
    `</svg>`,
    ``,
  ].join("\n");
}

function inside(shape, x, y) {
  let hit = false;
  for (let i = 0, j = shape.length - 1; i < shape.length; j = i++) {
    const [xi, yi] = shape[i];
    const [xj, yj] = shape[j];
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) hit = !hit;
  }
  return hit;
}

function onTile(x, y, radius) {
  const dx = Math.max(radius - x, 0, x - (24 - radius));
  const dy = Math.max(radius - y, 0, y - (24 - radius));
  return dx * dx + dy * dy <= radius * radius;
}

/**
 * The mark on a white tile as a PNG of `size` px. A file of pixels cannot follow the color scheme,
 * and the dark strokes alone would vanish on a dark tab, so these carry their own ground.
 */
function tile(size, { pad, radius }) {
  const { outer, inner, dot } = mark(pad);
  const steps = 8;
  const rows = Buffer.alloc(size * (size * 4 + 1));
  for (let row = 0; row < size; row++) {
    for (let column = 0; column < size; column++) {
      const sum = [0, 0, 0];
      let covered = 0;
      for (let i = 0; i < steps * steps; i++) {
        const x = ((column + ((i % steps) + 0.5) / steps) * 24) / size;
        const y = ((row + (Math.floor(i / steps) + 0.5) / steps) * 24) / size;
        const color = inside(dot, x, y) ? PRIMARY.light
          : inside(outer, x, y) || inside(inner, x, y) ? INK.light
          : onTile(x, y, radius) ? WHITE : null;
        if (!color) continue;
        covered++;
        color.forEach((part, at) => { sum[at] += part; });
      }
      if (!covered) continue;
      const at = row * (size * 4 + 1) + 1 + column * 4;
      sum.forEach((part, offset) => { rows[at + offset] = Math.round(part / covered); });
      rows[at + 3] = Math.round((255 * covered) / (steps * steps));
    }
  }
  return png(size, rows);
}

const CRC = Array.from({ length: 256 }, (_, start) => {
  let value = start;
  for (let bit = 0; bit < 8; bit++) value = value & 1 ? 0xedb88320 ^ (value >>> 1) : value >>> 1;
  return value >>> 0;
});

function crc(bytes) {
  let value = 0xffffffff;
  for (const byte of bytes) value = CRC[(value ^ byte) & 0xff] ^ (value >>> 8);
  return (value ^ 0xffffffff) >>> 0;
}

function chunk(type, body) {
  const head = Buffer.alloc(8);
  head.writeUInt32BE(body.length, 0);
  head.write(type, 4, "latin1");
  const tail = Buffer.alloc(4);
  tail.writeUInt32BE(crc(Buffer.concat([head.subarray(4), body])), 0);
  return Buffer.concat([head, body, tail]);
}

/** `rows` holds, for every row, a zero byte and then red, green, blue and alpha of each pixel. */
function png(size, rows) {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(size, 0);
  header.writeUInt32BE(size, 4);
  header[8] = 8;
  header[9] = 6;
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk("IHDR", header),
    chunk("IDAT", deflateSync(rows, { level: 9 })),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

/** An .ico file is a list of sizes followed by the pictures, here PNG files as they are. */
function ico(sizes) {
  const files = sizes.map((size) => tile(size, { pad: 3.5, radius: 5 }));
  const list = Buffer.alloc(6 + 16 * files.length);
  list.writeUInt16LE(1, 2);
  list.writeUInt16LE(files.length, 4);
  let offset = list.length;
  files.forEach((file, at) => {
    const entry = 6 + 16 * at;
    list[entry] = sizes[at];
    list[entry + 1] = sizes[at];
    list.writeUInt16LE(1, entry + 4);
    list.writeUInt16LE(32, entry + 6);
    list.writeUInt32LE(file.length, entry + 8);
    list.writeUInt32LE(offset, entry + 12);
    offset += file.length;
  });
  return Buffer.concat([list, ...files]);
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) {
  const out = (path) => new URL(`../src/${path}`, import.meta.url);
  await writeFile(out("lib/logo-shapes.json"), `${JSON.stringify(shapes(), null, 2)}\n`);
  await writeFile(out("app/icon.svg"), iconSvg());
  await writeFile(out("app/favicon.ico"), ico([16, 32, 48]));
  // A phone cuts the corners itself, so the tile fills the square and the mark keeps well inside.
  await writeFile(out("app/apple-icon.png"), tile(180, { pad: 5, radius: 0 }));
}
