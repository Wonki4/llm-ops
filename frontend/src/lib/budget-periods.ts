/** How often a budget starts again, as the backend writes it: "1d", "7d", "1mo", "10d" or "6h". */

export const MONTH = "1mo";
/** Those that are chosen by their name: a day, a week from Monday, and a month from its first day. */
export const NAMED = ["1d", "7d", MONTH] as const;
/** Hours start again at fixed times of the day, so only numbers that divide one can be chosen. */
export const HOURS = [1, 2, 3, 4, 6, 8, 12];
export const MOST_DAYS = 90;

/** What a spend adds up over. Start and end are days, or moments where the period is in hours. */
export interface Window {
  period: string;
  start: string;
  end: string;
}

export interface PeriodDraft {
  /** "" is a period that cannot be chosen here. A budget only LiteLLM has may have one, or none at all. */
  choice: (typeof NAMED)[number] | "custom" | "";
  count: string;
  unit: "h" | "d";
}

export function draftOf(period: string | null): PeriodDraft {
  const named = NAMED.find((x) => x === period);
  const [, count, unit] = (!named && period?.match(/^(\d+)([hd])$/)) || [];
  if (count) return { choice: "custom", count, unit: unit as "h" | "d" };
  return { choice: named ?? "", count: "", unit: "d" };
}

/** Why a number cannot be the period: it has a name of its own, or is out of range. */
export function problemOf({ choice, count, unit }: PeriodDraft): (typeof NAMED)[number] | "range" | null {
  if (choice !== "custom") return null;
  const text = count.trim();
  const number = /^[1-9]\d?$/.test(text) ? Number(text) : 0;
  if (unit === "h") return HOURS.includes(number) ? null : "range";
  if (number === 1) return "1d";
  if (number === 7) return "7d";
  if (number === 30) return MONTH;
  return number > 0 && number <= MOST_DAYS ? null : "range";
}

/** null where none is chosen, undefined for a number that cannot be one. */
export function periodOf(draft: PeriodDraft): string | null | undefined {
  if (draft.choice !== "custom") return draft.choice || null;
  return problemOf(draft) ? undefined : `${draft.count.trim()}${draft.unit}`;
}

const SAME: Record<string, string> = { "30d": MONTH, "24h": "1d", "1w": "7d" };

/** LiteLLM starts "30d" again on the first of the month too. */
export function fromLitellm(duration: string | null | undefined): string | null {
  return duration ? (SAME[duration] ?? duration) : null;
}

function hours(period: string): number {
  if (period === MONTH) return 30 * 24;
  const [, count, unit] = period.match(/^(\d+)([hd])$/) ?? [];
  return count ? Number(count) * (unit === "d" ? 24 : 1) : Infinity;
}

/** Whether a budget starts again sooner than `before`, where null never does. */
export function isShorter(period: string, before: string | null): boolean {
  return before === null || hours(period) < hours(before);
}
