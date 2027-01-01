import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import { inflateSync } from "node:zlib";
import { iconSvg, shapes } from "../scripts/build-icons.mjs";

const root = new URL("../", import.meta.url);
const read = (path) => readFile(new URL(path, root));

test("the tab icon and the mark on the screens are what the script draws now", async () => {
  assert.equal((await read("src/app/icon.svg")).toString(), iconSvg(), "run `node scripts/build-icons.mjs`");
  assert.deepEqual(JSON.parse(await read("src/lib/logo-shapes.json")), shapes(), "run `node scripts/build-icons.mjs`");
});

test("favicon.ico holds 16, 32 and 48 px, each a PNG", async () => {
  const file = await read("src/app/favicon.ico");
  const entries = Array.from({ length: file.readUInt16LE(4) }, (_, at) => 6 + 16 * at);
  assert.deepEqual(entries.map((entry) => file[entry]), [16, 32, 48]);
  for (const entry of entries) {
    const start = file.readUInt32LE(entry + 12);
    assert.equal(file.subarray(start + 1, start + 4).toString("latin1"), "PNG");
  }
  assert.equal(file.readUInt32LE(entries.at(-1) + 8) + file.readUInt32LE(entries.at(-1) + 12), file.length);
});

test("the apple icon is 180 px with no see-through corner", async () => {
  const file = await read("src/app/apple-icon.png");
  assert.deepEqual([file.readUInt32BE(16), file.readUInt32BE(20)], [180, 180]);
  // One data chunk follows the 33 bytes of signature and header; every row starts with a zero byte.
  const rows = inflateSync(file.subarray(41, 41 + file.readUInt32BE(33)));
  assert.deepEqual([rows[4], rows.at(-1)], [255, 255]);
});

test("the icons load before login", async () => {
  const [, pattern] = (await read("src/middleware.ts")).toString().match(/matcher: \["([^"]+)"\]/);
  const guarded = new RegExp(`^${pattern}$`);
  for (const path of ["/favicon.ico", "/icon.svg", "/apple-icon.png"]) assert.equal(guarded.test(path), false, path);
  assert.equal(guarded.test("/teams"), true);
});
