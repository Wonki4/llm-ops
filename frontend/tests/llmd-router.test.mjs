import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/llmd-router.ts", import.meta.url), "utf8");
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const {
  featureLabelKey, isMovingTag, toggleFeature, incompatibleFeatures, defaultRouter,
  switchRouterMode, setFeatureInput, cleanTags, deployBlockers, releaseEditChanges, routerTagRows, routerInputIssues, inputGatedByChart, unknownFeatureKeys, setResource, resourceValue,
} = await import(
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
  assert.deepEqual(incompatibleFeatures(r, SET_V09, "aggregated"), ["precise_prefix_cache"]);
});

test("incompatible features include mode mismatches, in the set's own order", () => {
  const r = { ...defaultRouter(SET_V1, "aggregated"), features: { precise_prefix_cache: {}, pd_disagg: {}, load_balance: {} } };
  assert.deepEqual(incompatibleFeatures(r, SET_V1, "aggregated"), ["pd_disagg"]);
  assert.deepEqual(incompatibleFeatures(r, SET_V1, "pd"), ["precise_prefix_cache"]);
  const both = { ...r, features: { precise_prefix_cache: {}, prefix_cache: {}, pd_disagg: {} } };
  assert.deepEqual(incompatibleFeatures(both, SET_V09, "aggregated"), ["pd_disagg", "precise_prefix_cache"]);
});

test("unknown keys come after the set's own, in router order", () => {
  const r = { ...defaultRouter(SET_V1, "aggregated"), features: { zzz: {}, aaa: {}, precise_prefix_cache: {} } };
  assert.deepEqual(incompatibleFeatures(r, SET_V09, "aggregated"), ["zzz", "aaa", "precise_prefix_cache"]);
});

test("compatible router has no incompatible features", () => {
  assert.deepEqual(incompatibleFeatures(defaultRouter(SET_V1, "aggregated"), SET_V1, "aggregated"), []);
});

test("advanced written for another set is incompatible", () => {
  const r = { ...defaultRouter(SET_V1, "aggregated"), advanced: { feature_set: "router-v0.9", epp_config: "x" } };
  assert.deepEqual(incompatibleFeatures(r, SET_V1, "aggregated"), ["advanced"]);
  assert.deepEqual(incompatibleFeatures(r, SET_V09, "aggregated"), []);
  assert.deepEqual(incompatibleFeatures({ ...r, advanced: { feature_set: "router-v1", epp_config: "x" } }, SET_V1, "aggregated"), []);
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

test("switchRouterMode resets features to the new mode's defaults, keeps epp, proxy and extra values and clears advanced", () => {
  const base = {
    ...defaultRouter(SET_V1, "aggregated"),
    epp: { replicas: 1, resources: { limits: { cpu: "2" } } },
    proxy: { resources: { requests: { memory: "1Gi" } } },
    extra_values: "tolerations: []",
    advanced: { feature_set: "router-v1", epp_config: "x" },
  };
  const r = switchRouterMode(base, SET_V1, "pd");
  assert.deepEqual(r.features, defaultRouter(SET_V1, "pd").features);
  assert.deepEqual(r.epp, base.epp);
  assert.deepEqual(r.proxy, base.proxy);
  assert.equal(r.extra_values, "tolerations: []");
  assert.equal(r.advanced, null);
  assert.ok(base.advanced);
});

test("switchRouterMode sets epp.replicas to 1 when the new defaults need a single EPP", () => {
  const base = { ...defaultRouter(SET_V1, "aggregated"), epp: { replicas: 3 } };
  assert.equal(switchRouterMode(base, SET_V1, "pd").epp.replicas, 1);
  assert.equal(switchRouterMode(base, SET_V1, "aggregated").epp.replicas, 3);
});

test("setFeatureInput sets and clears one input without touching the rest", () => {
  const base = defaultRouter(SET_V1, "aggregated");
  const r = setFeatureInput(base, "load_balance", "queue_weight", 5);
  assert.deepEqual(r.features.load_balance, { queue_weight: 5, kv_cache_weight: 2 });
  assert.equal(base.features.load_balance.queue_weight, 2);
  const cleared = setFeatureInput(r, "load_balance", "queue_weight", undefined);
  assert.deepEqual(cleared.features.load_balance, { kv_cache_weight: 2 });
  assert.equal(setFeatureInput(base, "nope", "x", 1), base);
});

test("a required input without a default blocks until filled", () => {
  const router = toggleFeature(defaultRouter(SET_V1, "aggregated"), "prefix_affinity", SET_V1, "aggregated");
  assert.deepEqual(routerInputIssues(router, SET_V1, "1.0.0"), [
    { feature: "prefix_affinity", field: "peak_prefill_throughput", reason: "required" },
  ]);
  const filled = setFeatureInput(router, "prefix_affinity", "peak_prefill_throughput", 1000);
  assert.deepEqual(routerInputIssues(filled, SET_V1, "1.0.0"), []);
  // pd mode ships the default, so nothing is missing.
  assert.deepEqual(routerInputIssues(defaultRouter(SET_V1, "pd"), SET_V1, "1.0.0"), []);
});

test("routerInputIssues checks min, max and whole numbers", () => {
  let r = defaultRouter(SET_V1, "pd");
  r = setFeatureInput(r, "prefix_affinity", "affinity_threshold", 1.5);
  r = setFeatureInput(r, "prefix_affinity", "max_prefix_tokens_to_match", -1);
  r = setFeatureInput(r, "pd_disagg", "decode_weight", 1.5);
  r = setFeatureInput(r, "pd_disagg", "non_cached_tokens", Number.NaN);
  assert.deepEqual(routerInputIssues(r, SET_V1, "1.0.0").map(i => `${i.feature}.${i.field}:${i.reason}`).sort(), [
    "pd_disagg.decode_weight:integer",
    "pd_disagg.non_cached_tokens:number",
    "prefix_affinity.affinity_threshold:max",
    "prefix_affinity.max_prefix_tokens_to_match:min",
  ].sort());
});

test("routerInputIssues ignores unknown features and inputs gated by chart version", () => {
  const gated = { ...num("block_size", 64, { minimum: 1, min_chart_version: "1.2.0" }) };
  const set = { ...SET_V1, features: [f("precise_prefix_cache", ["aggregated"], [gated])] };
  const router = { ...defaultRouter(SET_V1, "aggregated"), features: { precise_prefix_cache: { block_size: 0 }, gone: { x: 1 } } };
  assert.deepEqual(routerInputIssues(router, set, "1.0.0"), []);
  assert.equal(routerInputIssues(router, set, "1.2.0").length, 1);
});

test("inputGatedByChart compares chart versions", () => {
  const field = (v) => num("x", 1, { min_chart_version: v });
  assert.equal(inputGatedByChart(field(null), "1.0.0"), false);
  assert.equal(inputGatedByChart(field("1.2.0"), "1.1.9"), true);
  assert.equal(inputGatedByChart(field("1.2.0"), "v1.2.0"), false);
  assert.equal(inputGatedByChart(field("1.2.0"), "1.10.0"), false);
  assert.equal(inputGatedByChart(field("1.2.0"), ""), false);
});

test("unknownFeatureKeys lists enabled keys the set does not define", () => {
  const router = { ...defaultRouter(SET_V1, "aggregated"), features: { load_balance: {}, gone: {} } };
  assert.deepEqual(unknownFeatureKeys(router, SET_V1), ["gone"]);
  assert.deepEqual(toggleFeature(router, "gone", SET_V1, "aggregated").features, { load_balance: {} });
});

test("setResource edits one resource value and prunes empty sections", () => {
  let epp = setResource(undefined, "requests", "cpu", "500m");
  assert.deepEqual(epp, { resources: { requests: { cpu: "500m" } } });
  epp = setResource(epp, "limits", "memory", "2Gi");
  assert.deepEqual(epp.resources, { requests: { cpu: "500m" }, limits: { memory: "2Gi" } });
  assert.equal(resourceValue(epp, "limits", "memory"), "2Gi");
  assert.equal(resourceValue(undefined, "limits", "memory"), "");
  epp = setResource({ replicas: 2, ...epp }, "requests", "cpu", "");
  assert.deepEqual(epp, { replicas: 2, resources: { limits: { memory: "2Gi" } } });
  epp = setResource(epp, "limits", "memory", "  ");
  assert.deepEqual(epp, { replicas: 2 });
  // Other keys (ephemeral-storage) survive.
  const kept = setResource({ resources: { requests: { "ephemeral-storage": "1Gi", cpu: "1" } } }, "requests", "cpu", "");
  assert.deepEqual(kept, { resources: { requests: { "ephemeral-storage": "1Gi" } } });
});

const REL = (extra = {}) => ({
  id: "r1", name: "v1", feature_set: "router-v1", chart_version: "v1.0.0", epp_tag: "v0.9.0",
  envoy_repository: null, envoy_tag: null, sidecar_tag: "v0.4.0", ...extra,
});

test("cleanTags drops blanks and trims", () => {
  assert.equal(cleanTags({ epp: "  ", sidecar: "" }), null);
  assert.deepEqual(cleanTags({ epp: " main ", envoy: "" }), { epp: "main" });
});

test("deployBlockers names what the release's set cannot carry", () => {
  const sets = [SET_V1];
  const agg = defaultRouter(SET_V1, "aggregated");
  assert.deepEqual(deployBlockers(agg, REL(), sets, "aggregated"), []);
  assert.deepEqual(deployBlockers(null, REL(), sets, "aggregated"), []);
  assert.deepEqual(deployBlockers(agg, null, sets, "aggregated"), []);
  assert.deepEqual(deployBlockers(agg, REL(), [], "aggregated"), []);
  const odd = { ...agg, features: { ...agg.features, legacy_thing: {} } };
  assert.deepEqual(deployBlockers(odd, REL(), sets, "aggregated"), ["legacy_thing"]);
  const advanced = { ...agg, advanced: { feature_set: "router-v0.9", epp_config: "x" } };
  assert.deepEqual(deployBlockers(advanced, REL(), sets, "aggregated"), ["advanced"]);
  // the release's feature set decides, whatever chart version it carries
  assert.deepEqual(deployBlockers(advanced, REL({ chart_version: "v0.9.1" }), sets, "aggregated"), ["advanced"]);
  const matching = { ...agg, advanced: { feature_set: "router-v1", epp_config: "x" } };
  assert.deepEqual(deployBlockers(matching, REL({ chart_version: "v0.9.1" }), sets, "aggregated"), []);
});

test("releaseEditChanges sends only what the admin changed", () => {
  const routed = { llmd_release_id: "r1", llmd_image_tags: { epp: "v0.9.0", envoy: "v1" } };
  assert.equal(releaseEditChanges(routed, "r1", {}), null);
  assert.equal(releaseEditChanges(routed, "r1", { epp: "v0.9.0" }), null);
  assert.deepEqual(releaseEditChanges(routed, "r1", { epp: "main", envoy: "v1" }), { llmd_image_tags: { epp: "main" } });
  assert.deepEqual(releaseEditChanges(routed, "r2", { epp: " " }), { llmd_release_id: "r2" });
  assert.deepEqual(releaseEditChanges(routed, "r2", { epp: "x" }), { llmd_release_id: "r2", llmd_image_tags: { epp: "x" } });
  const legacy = { llmd_release_id: null, llmd_image_tags: null };
  assert.equal(releaseEditChanges(legacy, null, { epp: "main" }), null);
  assert.deepEqual(releaseEditChanges(legacy, "r1", {}), { llmd_release_id: "r1" });
});

test("routerTagRows shows effective tags and flags moving ones", () => {
  assert.deepEqual(routerTagRows({ epp: "main" }, REL(), false), [{ key: "epp", tag: "main", moving: true }]);
  assert.deepEqual(routerTagRows(null, REL({ envoy_repository: "e", envoy_tag: "v1.2" }), true), [
    { key: "epp", tag: "v0.9.0", moving: false },
    { key: "envoy", tag: "v1.2", moving: false },
    { key: "sidecar", tag: "v0.4.0", moving: false },
  ]);
  assert.deepEqual(routerTagRows({ sidecar: "latest" }, REL(), true).at(-1), { key: "sidecar", tag: "latest", moving: true });
  assert.deepEqual(routerTagRows(null, null, false), []);
});
