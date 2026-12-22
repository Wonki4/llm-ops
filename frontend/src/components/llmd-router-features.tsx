"use client";

import { useTranslations } from "next-intl";

import { useLlmdFeatureSets } from "@/hooks/use-api";
import { featureLabelKey } from "@/lib/llmd-router";
import type { RecipeRouter } from "@/types";
import { Badge } from "@/components/ui/badge";

/** The label of a router feature (a root message path from the backend), or the key itself when no set defines it. */
export function useFeatureLabel(): (key: string) => string {
  const tRoot = useTranslations();
  const { data: sets } = useLlmdFeatureSets();
  return (key) => {
    const labelKey = featureLabelKey(sets, key);
    return labelKey && tRoot.has(labelKey) ? tRoot(labelKey) : key;
  };
}

/** A router's enabled features as read-only badges, with a badge when the EPP config was written by hand. */
export function RouterFeatureBadges({ router }: { router: RecipeRouter | null | undefined }) {
  const t = useTranslations("llmd.deploy");
  const label = useFeatureLabel();
  if (!router) return <span className="text-xs text-muted-foreground">{t("noFeatures")}</span>;
  const keys = Object.keys(router.features);
  return (
    <div className="flex flex-wrap items-center gap-1.5" data-testid="router-features">
      {keys.map((key) => <Badge key={key} variant="secondary">{label(key)}</Badge>)}
      {router.advanced && <Badge variant="outline" data-testid="router-advanced-badge">{t("advancedBadge", { set: router.advanced.feature_set })}</Badge>}
      {keys.length === 0 && !router.advanced && <span className="text-xs text-muted-foreground">{t("noFeatures")}</span>}
    </div>
  );
}
