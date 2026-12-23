"use client";

// How often a budget starts again: the words for it, and the inputs to choose it.

import { useTranslations } from "next-intl";

import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import { draftOf, HOURS, MOST_DAYS, NAMED, periodOf, problemOf, type PeriodDraft, type Window } from "@/lib/budget-periods";
import { useLocaleTag } from "@/lib/locale";
import { money } from "@/lib/model-budgets";
import { cn } from "@/lib/utils";

/** Keeps words on one line. */
const together = (text: string) => text.replaceAll(" ", "\u00a0");

/** "January 1". A day comes as a date, the end of a raise as a moment. */
export function useDay() {
  const tag = useLocaleTag();
  return (date: string) => together(new Date(date).toLocaleDateString(tag, { month: "long", day: "numeric", timeZone: date.length === 10 ? "UTC" : undefined }));
}

export function usePeriodText() {
  const t = useTranslations("budgetPeriods");
  const tag = useLocaleTag();
  const day = useDay();
  const time = (moment: string) => new Date(moment).toLocaleTimeString(tag, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

  /** "1 day". What cannot be chosen here is said in LiteLLM's words. */
  function period(value: string | null): string {
    const { choice, count, unit } = draftOf(value);
    if (choice === "custom") return t(unit === "h" ? "hours" : "days", { count: Number(count) });
    return choice ? t(`every_${choice}`) : (value ?? t("never"));
  }
  /** "$5.00 / 1 day" */
  const budget = (amount: number, value: string | null) => `${money(amount)} ${together(`/ ${period(value)}`)}`;

  /** "Today $3.20" */
  function spent(amount: number, { period, start }: Window): string {
    const { choice, unit } = draftOf(period);
    if (choice && choice !== "custom") return t(`spent_${choice}`, { spent: money(amount) });
    return t("spentSince", { spent: money(amount), start: unit === "h" ? time(start) : day(start) });
  }

  /** When it starts again: "tomorrow", "January 1" or "18:00". */
  function again({ period, end }: Window): string {
    if (period === "1d") return t("tomorrow");
    if (draftOf(period).unit !== "h") return day(end);
    return new Date(end).toDateString() === new Date().toDateString() ? time(end) : t("tomorrowAt", { time: time(end) });
  }

  return { period, budget, spent, again };
}

const SMALL = "h-8 font-normal";

/** Chooses a period, in two cells of a grid and a line below. `before` is the one that applies until now, `other` one that cannot be chosen. */
export function PeriodInput({ name, draft, before, other, disabled, faint, bad, onChange }: { name: string; draft: PeriodDraft; before: string | null; other: string | null; disabled: boolean; faint: boolean; bad: boolean; onChange: (draft: PeriodDraft) => void }) {
  const t = useTranslations("budgetPeriods");
  const text = usePeriodText();
  const { choice, count, unit } = draft;
  const problem = problemOf(draft);
  const period = periodOf(draft);
  const color = faint && "text-muted-foreground";
  const isNew = period && period !== before;
  return (
    <>
      <FormSelect
        size="sm"
        aria-label={t("label", { name })}
        value={choice || "other"}
        disabled={disabled}
        className={cn(SMALL, "w-26 px-2.5 sm:w-28", color)}
        onValueChange={(value) => onChange({ ...draft, choice: value === "other" ? "" : (value as PeriodDraft["choice"]) })}
      >
        {!choice && <FormSelectItem value="other">{text.period(other)}</FormSelectItem>}
        {NAMED.map((x) => (
          <FormSelectItem key={x} value={x}>
            {text.period(x)}
          </FormSelectItem>
        ))}
        <FormSelectItem value="custom">{t("custom")}</FormSelectItem>
      </FormSelect>
      {choice === "custom" && (
        <div className="col-span-full flex justify-end gap-1.5 sm:@max-2xl:flex-col sm:@max-2xl:items-end">
          {unit === "h" ? (
            <FormSelect size="sm" aria-label={t("countLabel", { name })} aria-invalid={bad || undefined} value={count} disabled={disabled} className={cn(SMALL, "w-16 px-2.5 tabular-nums", color)} onValueChange={(value) => onChange({ ...draft, count: value })}>
              {HOURS.map((x) => (
                <FormSelectItem key={x} value={x}>
                  {x}
                </FormSelectItem>
              ))}
            </FormSelect>
          ) : (
            <Input aria-label={t("countLabel", { name })} aria-invalid={bad || undefined} inputMode="numeric" value={count} disabled={disabled} className={cn(SMALL, "w-16 px-2.5 text-right tabular-nums", color)} onChange={(e) => onChange({ ...draft, count: e.target.value })} />
          )}
          <FormSelect
            size="sm"
            aria-label={t("unitLabel", { name })}
            value={unit}
            disabled={disabled}
            className={cn(SMALL, "w-26 px-2.5", color)}
            onValueChange={(value) => onChange({ ...draft, unit: value as "h" | "d", count: value === "h" && !HOURS.includes(Number(count)) ? "" : count })}
          >
            <FormSelectItem value="h">{t("everyHours")}</FormSelectItem>
            <FormSelectItem value="d">{t("everyDays")}</FormSelectItem>
          </FormSelect>
        </div>
      )}
      {choice === "custom" && !disabled && (problem ? count.trim() || bad : isNew) && (
        <p role="status" className={cn("col-span-full ml-auto max-w-56 text-right text-xs font-normal break-keep", problem ? "text-destructive" : "text-muted-foreground")}>
          {problem ? (problem === "range" ? t(unit === "h" ? "badHours" : "badDays", { most: MOST_DAYS }) : t("hasName", { period: text.period(problem) })) : t(unit === "h" ? "hoursHint" : "daysHint", { count: Number(count) })}
        </p>
      )}
    </>
  );
}
