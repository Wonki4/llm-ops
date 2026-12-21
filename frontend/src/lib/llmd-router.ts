// Pure helpers for the llm-d router feature picker. They mirror the backend rules in
// backend/app/services/llmd_features (conflicts, requires_any, modes, mandatory_in).
import type { LlmdFeature, LlmdFeatureSet, RecipeRouter, RouterFeatureValues } from "@/types";

export type RouterMode = "aggregated" | "pd";

/** Tags that move under a release; the backend warns about them (MOVING_TAGS). */
const MOVING_TAGS: ReadonlySet<string> = new Set(["main", "latest"]);

export function isMovingTag(tag: string): boolean {
  return MOVING_TAGS.has(tag);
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
 * with and turns on what it requires; a feature that something enabled needs, or that the
 * mode makes mandatory, stays on. Returns the input itself when nothing can change.
 */
export function toggleFeature(router: RecipeRouter, key: string, set: LlmdFeatureSet, mode: RouterMode): RecipeRouter {
  if (router.advanced) return router;
  const feature = set.features.find(f => f.key === key);
  if (!feature) return router;
  const current = router.features;

  if (key in current) {
    if (feature.mandatory_in.includes(mode)) return router;
    const needed = set.features.some(
      other => other.key !== key && other.key in current && other.requires_any.includes(key)
        && !other.requires_any.some(k => k !== key && k in current),
    );
    if (needed) return router;
    const { [key]: _removed, ...rest } = current;
    void _removed;
    return { ...router, features: rest };
  }

  if (!feature.modes.includes(mode)) return router;
  const next: Record<string, RouterFeatureValues> = { ...current };
  const turnOn = (target: LlmdFeature) => {
    for (const other of target.conflicts) delete next[other];
    next[target.key] = featureDefaults(target);
  };
  turnOn(feature);
  if (!satisfied(feature, next)) {
    const required = feature.requires_any
      .map(k => set.features.find(f => f.key === k))
      .find((f): f is LlmdFeature => !!f && f.modes.includes(mode));
    if (required) turnOn(required);
  }
  // A conflict removed above may have been what another feature required.
  for (const other of set.features) {
    if (other.key in next && !satisfied(other, next)) delete next[other.key];
  }
  return { ...router, features: next };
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
