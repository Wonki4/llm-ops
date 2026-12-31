"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useLocaleTag } from "@/lib/locale";
import { formatInputTokens, presetRange, type UsagePreset } from "@/lib/usage";
import { NumberStrip } from "@/components/number-strip";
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

  const { input, cache } = formatInputTokens(totals.input_tokens, totals.cache_read_tokens, localeTag);
  return (
    <NumberStrip
      testId="usage-totals"
      cells={[
        { label: t("colRequests"), value: totals.api_requests.toLocaleString(localeTag) },
        { label: t("totalInput"), value: input, note: cache && t("totalCache", { tokens: cache }) },
        { label: t("colOutput"), value: totals.output_tokens.toLocaleString(localeTag) },
        { label: t("colUsage"), value: `$${totals.spend.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` },
      ]}
    />
  );
}
