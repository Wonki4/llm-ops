"use client";

import { useTranslations } from "next-intl";

import type { PageTab } from "@/components/page-tabs";
import { scopeQuery, type ServingScope } from "@/lib/serving-scope";

/** The two lists under one menu entry (K8s deployments, llm-d stacks); they keep the cluster/namespace scope. */
export function useServingDeployTabs(scope: ServingScope): PageTab[] {
  const t = useTranslations("serving");
  const query = scopeQuery(scope, true);
  return [
    { id: "deployments", label: t("tabDeployments"), href: `/admin/deployments${query}` },
    { id: "llmd", label: t("tabLlmd"), href: `/admin/llmd${query}` },
  ];
}
