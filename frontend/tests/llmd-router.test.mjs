import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/llmd-router.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { featureLabelKey, isMovingTag, toggleFeature, incompatibleFeatures, defaultRouter } = await import(
  `data:text/javascript;base64,${Buffer.from(js).toString("base64")}`
);

const BOTH = ["aggregated", "pd"];
const f = (key, modes, fields, extra = {}) => ({
  key, label_key: `llmd.feature.${key}`, modes, fields,
  requires_any: [], conflicts: [], single_epp: false, serving_change: false, mandatory_in: [], ...extra,
});
const num = (name, def, extra = {}) => ({
  name, kind: "int", default: def, minimum: 0, maximum: null, choices: [], required: false, min_chart_version: null, ...extra,
});

// Shape of GET /api/admin/llmd/feature-sets (backend llmd_features.feature_sets_payload).
const COMMON = [
  f("load_balance", BOTH, [num("queue_weight", 2), num("kv_cache_weight", 2)]),
  f("prefix_cache", BOTH, [
    num("weight", 3),
    { ...num("no_hit_lru", false), kind: "bool" },
    num("no_hit_lru_weight", 2),
  ], { conflicts: ["prefix_affinity"] }),
  f("prefix_affinity", BOTH, [
    num("peak_prefill_throughput", null, { required: true }),
    num("max_prefix_tokens_to_match", 131072),
    { ...num("affinity_threshold", 0.8), kind: "float", maximum: 1 },
  ], { conflicts: ["prefix_cache"], single_epp: true }),
  f("pd_disagg", ["pd"], [
    { ...num("decider", "always"), kind: "choice", choices: ["always", "prefix"] },
    num("non_cached_tokens", 0),
    num("decode_weight", 1),
  ], { single_epp: true, mandatory_in: ["pd"] }),
];
const MODE_DEFAULTS = {
  aggregated: { load_balance: {}, prefix_cache: {} },
  pd: { pd_disagg: {}, prefix_affinity: { peak_prefill_throughput: 33821 } },
};
const SET_V09 = { name: "router-v0.9", api_version: "llm-d.ai/v1alpha1", default_sidecar_args: [], mode_defaults: MODE_DEFAULTS, features: COMMON };
const PRECISE = f("precise_prefix_cache", ["aggregated"], [num("block_size", 64, { minimum: 1 })], {
  requires_any: ["prefix_cache", "prefix_affinity"], serving_change: true,
});
const SET_V1 = { ...SET_V09, name: "router-v1", api_version: "llm-d.ai/v1", features: [...COMMON, PRECISE] };

test("moving tags", () => {
  assert.equal(isMovingTag("main"), true);
  assert.equal(isMovingTag("latest"), true);
  assert.equal(isMovingTag("v1.1.0"), false);
  assert.equal(isMovingTag(""), false);
});

test("defaultRouter matches the backend mode defaults", () => {
  assert.deepEqual(defaultRouter(SET_V1, "aggregated"), {
    features: {
      load_balance: { queue_weight: 2, kv_cache_weight: 2 },
      prefix_cache: { weight: 3, no_hit_lru: false, no_hit_lru_weight: 2 },
    },
    epp: { replicas: 1 },
    proxy: {},
    extra_values: null,
    advanced: null,
  });
  assert.deepEqual(defaultRouter(SET_V1, "pd").features, {
    pd_disagg: { decider: "always", non_cached_tokens: 0, decode_weight: 1 },
    prefix_affinity: { peak_prefill_throughput: 33821, max_prefix_tokens_to_match: 131072, affinity_threshold: 0.8 },
  });
});

test("prefix_cache and prefix_affinity exclude each other", () => {
  const r = toggleFeature(defaultRouter(SET_V1, "aggregated"), "prefix_affinity", SET_V1, "aggregated");
  assert.ok(!("prefix_cache" in r.features) && "prefix_affinity" in r.features);
});

test("pd_disagg cannot be turned off in pd", () => {
  const r = toggleFeature(defaultRouter(SET_V1, "pd"), "pd_disagg", SET_V1, "pd");
  assert.ok("pd_disagg" in r.features);
});

test("advanced locks toggles", () => {
  const base = { ...defaultRouter(SET_V1, "aggregated"), advanced: { feature_set: "router-v1", epp_config: "x" } };
  assert.deepEqual(toggleFeature(base, "load_balance", SET_V1, "aggregated"), base);
});

test("toggling off removes a feature and does not mutate the input", () => {
  const base = defaultRouter(SET_V1, "aggregated");
  const snapshot = JSON.parse(JSON.stringify(base));
  const r = toggleFeature(base, "load_balance", SET_V1, "aggregated");
  assert.ok(!("load_balance" in r.features));
  assert.deepEqual(base, snapshot);
  const on = toggleFeature(r, "load_balance", SET_V1, "aggregated");
  assert.deepEqual(on.features.load_balance, { queue_weight: 2, kv_cache_weight: 2 });
  assert.ok(!("load_balance" in r.features));
});

test("turning on a dependent turns on what it requires", () => {
  const base = { ...defaultRouter(SET_V1, "aggregated"), features: { load_balance: {} } };
  const r = toggleFeature(base, "precise_prefix_cache", SET_V1, "aggregated");
  assert.deepEqual(Object.keys(r.features).sort(), ["load_balance", "precise_prefix_cache", "prefix_cache"]);
  assert.equal(r.features.precise_prefix_cache.block_size, 64);
  assert.deepEqual(base.features, { load_balance: {} });
});

test("a required feature stays on while its dependent is on", () => {
  const withPrecise = toggleFeature(defaultRouter(SET_V1, "aggregated"), "precise_prefix_cache", SET_V1, "aggregated");
  assert.ok("precise_prefix_cache" in withPrecise.features);
  const r = toggleFeature(withPrecise, "prefix_cache", SET_V1, "aggregated");
  assert.deepEqual(r, withPrecise);
  const off = toggleFeature(withPrecise, "precise_prefix_cache", SET_V1, "aggregated");
  const free = toggleFeature(off, "prefix_cache", SET_V1, "aggregated");
  assert.ok(!("prefix_cache" in free.features));
});

test("switching the prefix feature keeps the dependent satisfied", () => {
  const withPrecise = toggleFeature(defaultRouter(SET_V1, "aggregated"), "precise_prefix_cache", SET_V1, "aggregated");
  const r = toggleFeature(withPrecise, "prefix_affinity", SET_V1, "aggregated");
  assert.ok("prefix_affinity" in r.features && "precise_prefix_cache" in r.features);
  assert.ok(!("prefix_cache" in r.features));
});

test("incompatible features for an older set", () => {
  const r = { ...defaultRouter(SET_V1, "aggregated"), features: { load_balance: {}, prefix_cache: {}, precise_prefix_cache: {} } };
  assert.deepEqual(incompatibleFeatures(r, SET_V09, "aggregated", "v0.9.0"), ["precise_prefix_cache"]);
});

test("incompatible features include mode mismatches, in the set's own order", () => {
  const r = { ...defaultRouter(SET_V1, "aggregated"), features: { precise_prefix_cache: {}, pd_disagg: {}, load_balance: {} } };
  assert.deepEqual(incompatibleFeatures(r, SET_V1, "aggregated", "v1.1.0"), ["pd_disagg"]);
  assert.deepEqual(incompatibleFeatures(r, SET_V1, "pd", "v1.1.0"), ["precise_prefix_cache"]);
  const both = { ...r, features: { precise_prefix_cache: {}, prefix_cache: {}, pd_disagg: {} } };
  assert.deepEqual(incompatibleFeatures(both, SET_V09, "aggregated", "v0.9.0"), ["pd_disagg", "precise_prefix_cache"]);
});

test("unknown keys come after the set's own, in router order", () => {
  const r = { ...defaultRouter(SET_V1, "aggregated"), features: { zzz: {}, aaa: {}, precise_prefix_cache: {} } };
  assert.deepEqual(incompatibleFeatures(r, SET_V09, "aggregated", "v0.9.0"), ["zzz", "aaa", "precise_prefix_cache"]);
});

test("compatible router has no incompatible features", () => {
  assert.deepEqual(incompatibleFeatures(defaultRouter(SET_V1, "aggregated"), SET_V1, "aggregated", "v1.1.0"), []);
});

test("advanced written for another set is incompatible", () => {
  const r = { ...defaultRouter(SET_V1, "aggregated"), advanced: { feature_set: "router-v0.9", epp_config: "x" } };
  assert.deepEqual(incompatibleFeatures(r, SET_V1, "aggregated", "v1.1.0"), ["advanced"]);
  assert.deepEqual(incompatibleFeatures(r, SET_V09, "aggregated", "v0.9.0"), []);
  assert.deepEqual(incompatibleFeatures(r, SET_V09, "aggregated", "1.0.0"), ["advanced"]);
  assert.deepEqual(incompatibleFeatures({ ...r, advanced: { feature_set: "router-v1", epp_config: "x" } }, SET_V1, "aggregated", "1.0.0"), []);
});

test("turning on a single_epp feature sets epp.replicas to 1", () => {
  const base = { ...defaultRouter(SET_V1, "aggregated"), epp: { replicas: 3 } };
  const r = toggleFeature(base, "prefix_affinity", SET_V1, "aggregated");
  assert.equal(r.epp.replicas, 1);
  assert.equal(base.epp.replicas, 3);
  const plain = toggleFeature(base, "load_balance", SET_V1, "aggregated");
  assert.equal(plain.epp.replicas, 3);
});

test("an unmet requirement leaves the router untouched, conflicts included", () => {
  const x = f("x", BOTH, [], { requires_any: ["pd_disagg"], conflicts: ["load_balance"] });
  const set = { ...SET_V1, features: [...SET_V1.features, x] };
  const base = defaultRouter(set, "aggregated");
  assert.equal(toggleFeature(base, "x", set, "aggregated"), base);
});

test("a mandatory feature is never removed by a conflict", () => {
  const m = f("m", ["pd"], [], { conflicts: ["pd_disagg"] });
  const set = { ...SET_V1, features: [...SET_V1.features, m] };
  const base = defaultRouter(set, "pd");
  assert.equal(toggleFeature(base, "m", set, "pd"), base);
});

test("an enabled key the set does not define can be turned off", () => {
  const base = { ...defaultRouter(SET_V09, "aggregated"), features: { load_balance: {}, precise_prefix_cache: {} } };
  const r = toggleFeature(base, "precise_prefix_cache", SET_V09, "aggregated");
  assert.deepEqual(Object.keys(r.features), ["load_balance"]);
  assert.ok("precise_prefix_cache" in base.features);
});

test("featureLabelKey finds the label key of a feature in any set and is null for an unknown key", () => {
  const sets = [
    { features: [f("load_balance", BOTH, [])] },
    { features: [{ ...f("precise_prefix_cache", ["aggregated"], []), label_key: "llmd.feature.precisePrefixCache" }] },
  ];
  assert.equal(featureLabelKey(sets, "load_balance"), "llmd.feature.load_balance");
  assert.equal(featureLabelKey(sets, "precise_prefix_cache"), "llmd.feature.precisePrefixCache");
  assert.equal(featureLabelKey(sets, "nope"), null);
  assert.equal(featureLabelKey(undefined, "load_balance"), null);
});
