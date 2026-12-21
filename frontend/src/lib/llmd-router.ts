// Pure helpers for the llm-d router feature picker. They mirror the backend rules in
// backend/app/services/llmd_features (conflicts, requires_any, modes, mandatory_in).
import type { LlmdFeature, LlmdFeatureSet, RecipeRouter, RouterFeatureValues } from "@/types";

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
