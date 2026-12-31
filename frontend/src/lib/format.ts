/** How the portal writes a date and how long something took. Amounts of money are written by `money` in model-budgets. */

type Moment = string | number | null | undefined;

/**
 * Parse a timestamp of the backend. Some columns are stored in UTC and come without a zone
 * (`2026-07-16T10:47:43`), which `new Date()` would take for the viewer's own time.
 *
 * Only for moments. A day of the calendar, such as `2026-01-15` in a model's schedule, must not be shifted.
 */
export function parseServerDate(dateStr: string): Date {
  const hasTz = /[zZ]|[+-]\d{2}:?\d{2}$/.test(dateStr);
  return new Date(hasTz ? dateStr : `${dateStr}Z`);
}

function write(at: Moment, parts: number): string {
  if (typeof at === "string" && /^\d{4}-\d{2}-\d{2}$/.test(at)) return at;
  const time = typeof at === "string" ? parseServerDate(at) : new Date(at ?? NaN);
  if (Number.isNaN(time.getTime())) return "-";
  const two = (value: number) => String(value).padStart(2, "0");
  const date = `${time.getFullYear()}-${two(time.getMonth() + 1)}-${two(time.getDate())}`;
  return [date, [time.getHours(), time.getMinutes(), time.getSeconds()].slice(0, parts).map(two).join(":")].filter(Boolean).join(" ");
}

/** `2026-12-31` */
export const day = (at: Moment) => write(at, 0);
/** `2026-12-31 13:06` */
export const minute = (at: Moment) => write(at, 2);
/** `2026-12-31 13:06:44` */
export const second = (at: Moment) => write(at, 3);

/** `3분 20초` or `3m 20s`. Units that are zero are left out. */
export function elapsed(seconds: number, localeTag: string): string {
  let left = Math.max(0, Math.round(seconds));
  const parts: string[] = [];
  for (const [unit, size] of [["day", 86400], ["hour", 3600], ["minute", 60], ["second", 1]] as const) {
    const count = Math.floor(left / size);
    left -= count * size;
    if (count || (unit === "second" && !parts.length)) {
      parts.push(count.toLocaleString(localeTag, { style: "unit", unit, unitDisplay: "narrow" }));
    }
  }
  return parts.join(" ");
}

const UNITS: Record<string, string> = { d: "day", h: "hour", m: "minute", s: "second" };

/** How often a budget of LiteLLM starts again: `30d` is `30일` or `30d`. */
export function cycle(duration: string | null | undefined, localeTag: string): string {
  const [, count, unit] = duration?.match(/^(\d+)([dhms])$/) ?? [];
  return unit ? Number(count).toLocaleString(localeTag, { style: "unit", unit: UNITS[unit], unitDisplay: "narrow" }) : duration || "-";
}
