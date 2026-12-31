import type { PdConfig, ServingRecipeInput } from "@/types";
import { missingToolCallParser } from "@/lib/serving-engines";

/** One field that keeps the recipe from being saved: the DOM id of its control and the text for it. */
export type RecipeIssue = {
  id: string;
  message: "nameMissing" | "imageMissing" | "modelPathMissing" | "toolParserRequired" | "routerInputInvalid" | "pdKvExtraInvalid";
};

/** The shared KV text as an object: `{}` when empty, null when it is not a JSON object. */
export function kvExtraOf(text: string): Record<string, unknown> | null {
  if (!text.trim()) return {};
  try {
    const parsed: unknown = JSON.parse(text);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed as Record<string, unknown> : null;
  } catch {
    return null;
  }
}

/** With settings of their own in both pools, the shared KV fields are off the screen (and out of use). */
export function poolsHaveSettings(pd: PdConfig): boolean {
  return !!pd.prefill?.pd_extras && !!pd.decode?.pd_extras;
}

/**
 * Everything the user has to fix before the recipe can be saved, in the order of the screen.
 * The name matters on save only, not for a preview.
 */
export function recipeIssues(
  form: ServingRecipeInput,
  kvExtraText: string,
  routerInputs: { feature: string; field: string }[],
  { requireName }: { requireName: boolean },
): RecipeIssue[] {
  const issues: RecipeIssue[] = [];
  if (requireName && !form.name.trim()) issues.push({ id: "recipe-name", message: "nameMissing" });
  const isPd = form.serving_mode === "pd";
  const pd: PdConfig = form.pd_config ?? {};
  const pools = isPd
    ? [{ prefix: "pd-prefill", pool: pd.prefill ?? {} }, { prefix: "pd-decode", pool: pd.decode ?? {} }]
    : [{ prefix: "recipe", pool: form }];
  for (const { prefix, pool } of pools) {
    if (!pool.image?.trim()) issues.push({ id: `${prefix}-image`, message: "imageMissing" });
    if (!pool.model_path?.trim()) issues.push({ id: `${prefix}-model-path`, message: "modelPathMissing" });
    if ((isPd || form.engine === "vllm") && missingToolCallParser(pool.engine_args, pool.vllm_extra_args)) {
      issues.push({ id: `${prefix}-arg-tool-call-parser`, message: "toolParserRequired" });
    }
  }
  for (const { feature, field } of routerInputs) {
    issues.push({ id: `router-input-${feature}-${field}`, message: "routerInputInvalid" });
  }
  if (isPd && !poolsHaveSettings(pd) && !kvExtraOf(kvExtraText)) issues.push({ id: "pd-kv-extra", message: "pdKvExtraInvalid" });
  return issues;
}
