"use client";

import { useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";

import type { PageTab } from "@/components/page-tabs";
import { VALIDATIONS } from "@/lib/recipe-validation";

/** The two lists under one menu entry; they keep the cluster/namespace scope. */
export function useBenchmarkTabs(): PageTab[] {
  const t = useTranslations("recipeValidation");
  const params = useSearchParams();
  const query = new URLSearchParams();
  for (const key of ["cluster", "ns"]) if (params.has(key)) query.set(key, params.get(key)!);
  const scope = query.size ? `?${query}` : "";
  return [
    { id: "validations", label: t("title"), href: `${VALIDATIONS}${scope}` },
    { id: "runs", label: t("measurements"), href: `/admin/benchmarks${scope}` },
  ];
}
