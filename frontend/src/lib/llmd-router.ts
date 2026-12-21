// Pure helpers for the llm-d router feature picker. They mirror the backend rules in
// backend/app/services/llmd_features (conflicts, requires_any, modes, mandatory_in).
import type {
  LlmdFeature, LlmdFeatureSet, LlmdImageTags, LlmdInputField, LlmdRelease, RecipeRouter, RouterFeatureValues,
} from "@/types";

export type RouterMode = "aggregated" | "pd";

/** Tags that move under a release; the backend warns about them (MOVING_TAGS). */
const MOVING_TAGS: ReadonlySet<string> = new Set(["main", "latest"]);

export function isMovingTag(tag: string): boolean {
  return MOVING_TAGS.has(tag);
}

/** The message key (a full path such as `llmd.feature.loadBalance`) that labels a feature, or null when no feature set defines it. */
export function featureLabelKey(sets: readonly LlmdFeatureSet[] | undefined, key: string): string | null {
  for (const set of sets ?? []) {
    const feature = set.features.find(f => f.key === key);
    if (feature) return feature.label_key;
  }
  return null;
}

/** The feature set a chart version maps to: below 1.0 is router-v0.9, anything else router-v1. */
export function featureSetForChart(chartVersion: string): string {
  const match = /^v?(\d+)\./.exec(String(chartVersion ?? "").trim());
  return match && Number(match[1]) < 1 ? "router-v0.9" : "router-v1";
}

function featureDefaults(feature: LlmdFeature): RouterFeatureValues {
  const out: RouterFeatureValues = {};
  for (const field of feature.fields) {
    if (field.default !== null && field.default !== undefined) out[field.name] = field.default;
  }
  return out;
}

/** The backend's default router for a mode: mode defaults over the inputs' defaults. */
export function defaultRouter(set: LlmdFeatureSet, mode: RouterMode): RecipeRouter {
  const features: Record<string, RouterFeatureValues> = {};
  for (const [key, overrides] of Object.entries(set.mode_defaults?.[mode] ?? {})) {
    const feature = set.features.find(f => f.key === key);
    if (!feature) continue;
    features[key] = { ...featureDefaults(feature), ...overrides };
  }
  return { features, epp: { replicas: 1 }, proxy: {}, extra_values: null, advanced: null };
}

function satisfied(feature: LlmdFeature, features: Record<string, unknown>): boolean {
  return feature.requires_any.length === 0 || feature.requires_any.some(k => k in features);
}

/**
 * The router after the user flips one feature. Turning one on turns off what it conflicts
 * with, turns on what it requires and, for a `single_epp` feature, sets `epp.replicas` to 1.
 * A feature that an enabled one needs, or that the mode makes mandatory, stays on. Turning off
 * a key the set does not define always works. Returns the input itself when nothing can change.
 */
export function toggleFeature(router: RecipeRouter, key: string, set: LlmdFeatureSet, mode: RouterMode): RecipeRouter {
  if (router.advanced) return router;
  const feature = set.features.find(f => f.key === key);
  const current = router.features;
  const remove = (k: string): RecipeRouter => {
    const { [k]: _removed, ...rest } = current;
    void _removed;
    return { ...router, features: rest };
  };

  if (key in current) {
    if (!feature) return remove(key); // dropped after the feature set changed
    if (feature.mandatory_in.includes(mode)) return router;
    // A feature may go off while an alternative requirement is still on; the backend allows it.
    const needed = set.features.some(
      other => other.key !== key && other.key in current && other.requires_any.includes(key)
        && !other.requires_any.some(k => k !== key && k in current),
    );
    return needed ? router : remove(key);
  }

  if (!feature || !feature.modes.includes(mode)) return router;
  const mandatory = (k: string) => !!set.features.find(f => f.key === k)?.mandatory_in.includes(mode);
  const next: Record<string, RouterFeatureValues> = { ...current };
  const targets: LlmdFeature[] = [feature];

  // Check what it requires before changing anything.
  const afterConflicts = (k: string) => k in current && !feature.conflicts.includes(k);
  if (feature.requires_any.length > 0 && !feature.requires_any.some(afterConflicts)) {
    const required = feature.requires_any
      .map(k => set.features.find(f => f.key === k))
      .find((f): f is LlmdFeature => !!f && f.modes.includes(mode) && !feature.conflicts.includes(f.key));
    if (!required) return router;
    targets.push(required);
  }
  for (const target of targets) {
    for (const other of target.conflicts) {
      if (!(other in next)) continue;
      if (mandatory(other)) return router;
      delete next[other];
    }
    next[target.key] = featureDefaults(target);
  }
  // A conflict removed above may have been what another feature required.
  for (const other of set.features) {
    if (other.key in next && !satisfied(other, next)) {
      if (mandatory(other.key)) return router;
      delete next[other.key];
    }
  }
  const single = targets.some(t => t.single_epp);
  const epp = single && router.epp.replicas !== 1 ? { ...router.epp, replicas: 1 } : router.epp;
  return { ...router, features: next, epp };
}

/**
 * Keys that the target set cannot carry: enabled features it does not define, or that its
 * modes exclude, in the set's own order (unknown keys after, in router order). An advanced
 * EPP config written for another feature set gives `["advanced"]`.
 */
export function incompatibleFeatures(
  router: RecipeRouter,
  set: LlmdFeatureSet,
  mode: RouterMode,
  chartVersion: string,
): string[] {
  if (router.advanced) {
    const target = featureSetForChart(chartVersion);
    return router.advanced.feature_set !== target ? ["advanced"] : [];
  }
  const enabled = Object.keys(router.features);
  const defined = new Set(set.features.map(f => f.key));
  const known = set.features.filter(f => enabled.includes(f.key) && !f.modes.includes(mode)).map(f => f.key);
  return [...known, ...enabled.filter(k => !defined.has(k))];
}

/** Dotted numeric parts of a chart version, ignoring a leading `v` and any `-rc`/`+build` suffix; null when it has none. */
function versionParts(version: string): number[] | null {
  const match = /^v?(\d+(?:\.\d+)*)/.exec(String(version ?? "").trim());
  return match ? match[1].split(".").map(Number) : null;
}

/** True when the input needs a newer chart than the release's, so it is shown but disabled. An unparsable version never gates. */
export function inputGatedByChart(field: LlmdInputField, chartVersion: string): boolean {
  if (!field.min_chart_version) return false;
  const need = versionParts(field.min_chart_version);
  const have = versionParts(chartVersion);
  if (!need || !have) return false;
  for (let i = 0; i < Math.max(need.length, have.length); i++) {
    const a = have[i] ?? 0;
    const b = need[i] ?? 0;
    if (a !== b) return a < b;
  }
  return false;
}

/**
 * The router after a mode switch: features reset to the new mode's defaults (the old mode's
 * features do not carry over), EPP, proxy and extra values stay, and `advanced` is cleared
 * because EPP configs differ per mode. A single-EPP default forces `epp.replicas` to 1.
 */
export function switchRouterMode(router: RecipeRouter, set: LlmdFeatureSet, mode: RouterMode): RecipeRouter {
  const features = defaultRouter(set, mode).features;
  const single = Object.keys(features).some(k => set.features.find(f => f.key === k)?.single_epp);
  const epp = single && router.epp.replicas !== 1 ? { ...router.epp, replicas: 1 } : router.epp;
  return { ...router, features, epp, advanced: null };
}

/** One input of an enabled feature set (`undefined` clears it, so the default applies). Returns the input when the feature is off. */
export function setFeatureInput(
  router: RecipeRouter, key: string, name: string, value: number | boolean | string | undefined,
): RecipeRouter {
  const current = router.features[key];
  if (!current) return router;
  const { [name]: _old, ...rest } = current;
  void _old;
  return { ...router, features: { ...router.features, [key]: value === undefined ? rest : { ...rest, [name]: value } } };
}

export type RouterInputReason = "required" | "number" | "integer" | "min" | "max";
export interface RouterInputIssue { feature: string; field: string; reason: RouterInputReason }

/**
 * What the backend's `normalize_router` would reject in the enabled features' inputs: a required
 * input without a default left empty, a non-number, a fraction in an integer input, a value outside
 * min/max. Inputs the chart is too old for are skipped (they are disabled), as are unknown features.
 */
export function routerInputIssues(router: RecipeRouter, set: LlmdFeatureSet, chartVersion: string): RouterInputIssue[] {
  const issues: RouterInputIssue[] = [];
  for (const [key, values] of Object.entries(router.features)) {
    const feature = set.features.find(f => f.key === key);
    if (!feature) continue;
    for (const field of feature.fields) {
      if (inputGatedByChart(field, chartVersion)) continue;
      const value = values?.[field.name];
      const add = (reason: RouterInputReason) => issues.push({ feature: key, field: field.name, reason });
      if (value === undefined || value === null || value === "") {
        if (field.required && (field.default === null || field.default === undefined)) add("required");
        continue;
      }
      if (field.kind === "bool" || field.kind === "choice") continue;
      if (typeof value !== "number" || !Number.isFinite(value)) add("number");
      else if (field.kind === "int" && !Number.isInteger(value)) add("integer");
      else if (field.minimum !== null && value < field.minimum) add("min");
      else if (field.maximum !== null && value > field.maximum) add("max");
    }
  }
  return issues;
}

/** Enabled keys that no feature in the set defines (toggling one off drops it). */
export function unknownFeatureKeys(router: RecipeRouter, set: LlmdFeatureSet): string[] {
  const defined = new Set(set.features.map(f => f.key));
  return Object.keys(router.features).filter(k => !defined.has(k));
}

type ResourceSection = { resources?: Record<string, unknown> } & Record<string, unknown>;
type ResourceBucket = "requests" | "limits";

/** A cpu/memory value out of an `epp` or `proxy` section, as text for an input. */
export function resourceValue(section: ResourceSection | undefined, bucket: ResourceBucket, name: string): string {
  const entries = section?.resources?.[bucket];
  const value = entries && typeof entries === "object" ? (entries as Record<string, unknown>)[name] : undefined;
  return value === undefined || value === null ? "" : String(value);
}

/** The section with one resource value set (blank removes it); emptied buckets and `resources` are dropped. */
export function setResource<T extends ResourceSection>(section: T | undefined, bucket: ResourceBucket, name: string, value: string): T {
  const base = (section ?? {}) as ResourceSection;
  const { resources, ...others } = base;
  const { [bucket]: current, ...otherBuckets } = (resources ?? {}) as Record<string, unknown>;
  const entries = { ...((current && typeof current === "object" ? current : {}) as Record<string, unknown>) };
  const text = value.trim();
  if (text) entries[name] = text;
  else delete entries[name];
  const nextResources = { ...otherBuckets, ...(Object.keys(entries).length ? { [bucket]: entries } : {}) };
  return { ...others, ...(Object.keys(nextResources).length ? { resources: nextResources } : {}) } as T;
}

/** Tag overrides without blank entries; null when nothing is left. */
export function cleanTags(tags: Record<string, string>): LlmdImageTags | null {
  const out = Object.fromEntries(Object.entries(tags).map(([k, v]) => [k, v.trim()]).filter(([, v]) => v !== ""));
  return Object.keys(out).length > 0 ? (out as LlmdImageTags) : null;
}

/**
 * Why a recipe's router cannot run on a release: the feature keys (or `"advanced"`) that the
 * release's feature set cannot carry. Empty while the release or its set is not loaded yet,
 * and for a recipe without a router.
 */
export function deployBlockers(
  router: RecipeRouter | null | undefined,
  release: LlmdRelease | null | undefined,
  sets: readonly LlmdFeatureSet[] | undefined,
  mode: RouterMode,
): string[] {
  if (!router || !release) return [];
  const set = sets?.find(s => s.name === release.feature_set);
  return set ? incompatibleFeatures(router, set, mode, release.chart_version) : [];
}

/**
 * What an edit sends for the release picker, only when the admin changed something. A deployment
 * without a release sends nothing until one is picked (a release in the body opts in to the 400
 * refusal mode). Switching release sends the new release with the overrides typed since; staying
 * on it sends just the overrides that differ from the deployment's tags.
 */
export function releaseEditChanges(
  dep: { llmd_release_id: string | null; llmd_image_tags: LlmdImageTags | null },
  value: string | null,
  tags: Record<string, string>,
): { llmd_release_id?: string; llmd_image_tags?: LlmdImageTags } | null {
  const cleaned = cleanTags(tags);
  if (value !== null && value !== dep.llmd_release_id) {
    return { llmd_release_id: value, ...(cleaned ? { llmd_image_tags: cleaned } : {}) };
  }
  if (dep.llmd_release_id === null || !cleaned) return null;
  const changed = Object.fromEntries(
    Object.entries(cleaned).filter(([k, v]) => dep.llmd_image_tags?.[k as keyof LlmdImageTags] !== v),
  ) as LlmdImageTags;
  return Object.keys(changed).length > 0 ? { llmd_image_tags: changed } : null;
}

export interface RouterTagRow { key: "epp" | "envoy" | "sidecar"; tag: string; moving: boolean }

/** The tags a deployment runs (its stored ones, else the release's), for the router card. Sidecar only on P/D. */
export function routerTagRows(
  tags: LlmdImageTags | null | undefined,
  release: LlmdRelease | null | undefined,
  pd: boolean,
): RouterTagRow[] {
  const rows: RouterTagRow[] = [];
  const add = (key: RouterTagRow["key"], fallback: string | null | undefined) => {
    const tag = tags?.[key]?.trim() || fallback || "";
    if (tag) rows.push({ key, tag, moving: isMovingTag(tag) });
  };
  add("epp", release?.epp_tag);
  add("envoy", release?.envoy_repository ? release.envoy_tag : null);
  if (pd) add("sidecar", release?.sidecar_tag);
  return rows;
}
