"use client";

import Link from "next/link";
import { BadgeCheck } from "lucide-react";
import { useTranslations } from "next-intl";

import { Badge } from "@/components/ui/badge";
import type { RecipeValidationMark } from "@/types";

const STYLE = "border-emerald-600/30 bg-emerald-600/10 text-emerald-700 dark:text-emerald-400";

/**
 * Marks a recipe whose current settings a validation measured and passed.
 * Links to that validation, except with `plain`: inside a button, where a link cannot nest, and in the
 * deploy dialogs, which team operators use without access to validations.
 */
export function RecipeValidatedBadge({ mark, plain }: { mark?: RecipeValidationMark | null; plain?: boolean }) {
  const t = useTranslations("servingRecipes");
  if (!mark) return null;
  const hint = t(mark.outcome === "selected" ? "validatedSelectedHint" : "validatedPassedHint", { name: mark.name });
  const label = <><BadgeCheck aria-hidden />{t("validated")}</>;
  if (plain) return <Badge variant="outline" className={STYLE} title={hint} data-testid="recipe-validated">{label}</Badge>;
  return <Badge asChild variant="outline" className={STYLE} data-testid="recipe-validated">
    <Link href={`/admin/benchmarks/validations/${mark.id}`} title={hint}>{label}</Link>
  </Badge>;
}
