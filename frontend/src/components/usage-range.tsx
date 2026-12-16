"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useLocaleTag } from "@/lib/locale";
import { presetRange, type UsagePreset } from "@/lib/usage";
import { InputTokens } from "@/components/input-tokens";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { UsageTokenBreakdown } from "@/types";

/** The date range of a usage view: a preset, or any two dates (inclusive, `YYYY-MM-DD`). */
export function useUsageRange(initial: Exclude<UsagePreset, "custom"> = "today") {
  const first = presetRange(initial)!;
  const [preset, setPreset] = useState<UsagePreset>(initial);
  const [startDate, setStartDate] = useState(first.start);
  const [endDate, setEndDate] = useState(first.end);

  return {
    preset,
    startDate,
    endDate,
    applyPreset(next: Exclude<UsagePreset, "custom">) {
      const range = presetRange(next)!;
      setPreset(next);
      setStartDate(range.start);
      setEndDate(range.end);
    },
    setStart(date: string) {
      setPreset("custom");
      setStartDate(date);
    },
    setEnd(date: string) {
      setPreset("custom");
      setEndDate(date);
    },
  };
}

export function UsageRangeFilter({ range }: { range: ReturnType<typeof useUsageRange> }) {
  const t = useTranslations("teamDetail");
  const presets = [
    { value: "today", label: t("usagePresetToday") },
    { value: "7d", label: t("usagePreset7d") },
    { value: "month", label: t("usagePresetMonth") },
    { value: "30d", label: t("usagePreset30d") },
  ] as const;

  return (
    <div className="flex flex-wrap items-end gap-3">
      <div className="flex gap-1">
        {presets.map((p) => (
          <Button
            key={p.value}
            variant={range.preset === p.value ? "default" : "outline"}
            size="sm"
            onClick={() => range.applyPreset(p.value)}
          >
            {p.label}
          </Button>
        ))}
      </div>
      <div className="flex items-end gap-2">
        <label className="space-y-1">
          <span className="block text-xs text-muted-foreground">{t("usageStart")}</span>
          <Input
            type="date"
            value={range.startDate}
            max={range.endDate}
            className="h-9 w-[150px]"
            onChange={(e) => range.setStart(e.target.value)}
          />
        </label>
        <label className="space-y-1">
          <span className="block text-xs text-muted-foreground">{t("usageEnd")}</span>
          <Input
            type="date"
            value={range.endDate}
            min={range.startDate}
            className="h-9 w-[150px]"
            onChange={(e) => range.setEnd(e.target.value)}
          />
        </label>
      </div>
    </div>
  );
}

export function UsageTotals({
  totals,
}: {
  totals: UsageTokenBreakdown & { api_requests: number; spend: number };
}) {
  const t = useTranslations("teamDetail");
  const localeTag = useLocaleTag();

  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-4" data-testid="usage-totals">
      <div className="rounded-lg border p-3">
        <div className="text-xs text-muted-foreground">{t("colRequests")}</div>
        <div className="text-xl font-bold tabular-nums">{totals.api_requests.toLocaleString(localeTag)}</div>
      </div>
      <div className="rounded-lg border p-3">
        <div className="text-xs text-muted-foreground">{t("colInput")}</div>
        <div className="text-xl font-bold">
          <InputTokens input={totals.input_tokens} cacheRead={totals.cache_read_tokens} />
        </div>
      </div>
      <div className="rounded-lg border p-3">
        <div className="text-xs text-muted-foreground">{t("colOutput")}</div>
        <div className="text-xl font-bold tabular-nums">{totals.output_tokens.toLocaleString(localeTag)}</div>
      </div>
      <div className="rounded-lg border p-3">
        <div className="text-xs text-muted-foreground">{t("colUsage")}</div>
        <div className="text-xl font-bold tabular-nums">${totals.spend.toFixed(2)}</div>
      </div>
    </div>
  );
}
