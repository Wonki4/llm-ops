import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/capacity-scaling.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { baselineKey, countsMessage, scalingNotes } = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);

const messages = Object.fromEntries(await Promise.all(["ko", "en"].map(async (locale) => [
  locale, JSON.parse(await readFile(new URL(`../messages/${locale}.json`, import.meta.url), "utf8")).deploymentCapacity,
])));

const scaling = (changes = {}) => ({
  measured: { aggregated: 1 }, current: { aggregated: 4 }, limiting: null, affinity: true, discount_percent: 0, factor: 4,
  ...changes,
});
const pools = (prefill, decode, changes) => scaling({
  measured: { prefill: 3, decode: 2 }, current: { prefill, decode }, ...changes,
});

test("the counts of an ordinary deployment are replicas", () => {
  assert.deepEqual(countsMessage(scaling()), ["countsReplicas", { measured: 1, current: 4 }]);
  assert.deepEqual(scalingNotes(scaling()), []);
});

test("the counts of a disaggregated deployment are named per pool", () => {
  assert.deepEqual(countsMessage(pools(6, 4, { factor: 2 })), [
    "countsPools", { measuredPrefill: 3, measuredDecode: 2, prefill: 6, decode: 4 },
  ]);
  assert.deepEqual(scalingNotes(pools(6, 4, { factor: 2 })), []);
});

test("a changed pool ratio names the pool that decided", () => {
  assert.deepEqual(scalingNotes(pools(6, 2, { factor: 1, limiting: "decode" })), [["ratioChanged", { pool: "Decode", factor: 1 }]]);
  assert.deepEqual(scalingNotes(pools(4, 3, { factor: 4 / 3, limiting: "prefill" })), [
    ["ratioChanged", { pool: "Prefill", factor: 1.33 }],
  ]);
});

test("growing without prefix routing says so, discounted or not", () => {
  assert.deepEqual(scalingNotes(scaling({ affinity: false, discount_percent: 20, factor: 3.2 })), [["scaledDiscount", { percent: 20 }]]);
  assert.deepEqual(scalingNotes(scaling({ affinity: false })), [["scaledNoAffinity", {}]]);
  // From 5 to 6 replicas the discount takes the whole increase away.
  assert.deepEqual(scalingNotes(scaling({ affinity: false, discount_percent: 20, factor: 1 })), [["growthDiscounted", { percent: 20 }]]);
  // Fewer replicas share a prefix better, not worse.
  assert.deepEqual(scalingNotes(scaling({ affinity: false, current: { aggregated: 1 }, factor: 0.5 })), []);
});

test("one run measured for two deployments is two choices", () => {
  assert.notEqual(baselineKey({ id: "run", deployment_id: "a" }), baselineKey({ id: "run", deployment_id: "b" }));
});

test("every message exists in both languages and uses the values it is given", () => {
  const used = [
    countsMessage(scaling()), countsMessage(pools(6, 4)),
    ...scalingNotes(pools(4, 3, { limiting: "prefill", discount_percent: 20, affinity: false, factor: 1 })),
    ...scalingNotes(scaling({ affinity: false, discount_percent: 20 })),
    ...scalingNotes(scaling({ affinity: false })),
  ];
  assert.deepEqual(used.map(([key]) => key), [
    "countsReplicas", "countsPools", "ratioChanged", "growthDiscounted", "scaledDiscount", "scaledNoAffinity",
  ]);
  for (const [key, values] of used) {
    for (const locale of ["ko", "en"]) {
      assert.ok(messages[locale][key], `${locale}.${key}`);
      const names = [...messages[locale][key].matchAll(/\{(\w+)/g)].map((m) => m[1]);
      assert.deepEqual(new Set(names.filter((n) => n in values)), new Set(Object.keys(values)), `${locale}.${key}`);
    }
  }
});
