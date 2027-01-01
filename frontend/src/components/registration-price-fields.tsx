"use client";

import { useTranslations } from "next-intl";

import { pricesOf, type PriceDraft } from "@/lib/registration-prices";
import { Input } from "@/components/ui/input";

const FIELDS = ["input", "output", "cache_read"] as const;

/** What the model costs in USD per 1M tokens, asked for where it is registered in LiteLLM. */
export function RegistrationPriceFields({ draft, wrong, onChange }: {
  draft: PriceDraft; wrong: boolean; onChange: (draft: PriceDraft) => void;
}) {
  const t = useTranslations("registrationPrices");
  const prices = pricesOf(draft);
  return (
    <fieldset className="space-y-2" data-testid="registration-prices">
      <legend className="text-sm font-medium">{t("title")}</legend>
      <div className="grid gap-2 sm:grid-cols-3">
        {FIELDS.map((field) => (
          <label key={field} className="space-y-1 text-xs text-muted-foreground">
            {t(field)}
            <Input
              type="number" min="0" step="any" className="font-mono text-foreground"
              value={draft[field]} placeholder={field === "cache_read" ? draft.input : undefined}
              onChange={(e) => onChange({ ...draft, [field]: e.target.value })}
            />
          </label>
        ))}
      </div>
      {wrong && <p role="alert" className="text-sm text-destructive">{t("wrong")}</p>}
      {prices === null && <p className="text-sm text-amber-700 dark:text-amber-400">{t("none")}</p>}
      {prices && !draft.cache_read.trim() && <p className="text-xs text-muted-foreground">{t("cacheHint")}</p>}
    </fieldset>
  );
}
