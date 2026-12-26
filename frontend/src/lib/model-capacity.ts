import { parseLimit } from "./model-rate-limits";

export const RATES = ["rpm", "input_tpm", "output_tpm"] as const;
export type Rate = (typeof RATES)[number];
export type Rates = Record<Rate, number | null>;
export type Draft = Record<Rate, string>;

/** The seconds until the first token that can be asked for, and the days to look back. */
export const TARGETS = [1, 2, 3, 5, 10, 20, 30, 60];
export const PERIODS = [1, 3, 7, 14, 30];

/** What was saved last for one of the names. `everywhere` is false while another of them has other values or none. */
export type StoredCapacity = Rates & { first_token: number; updated_by: string | null; updated_at: string; everywhere: boolean };

/** The busiest minute of an hour, for each rate by itself. `slow` is null when nothing of it tells. */
export type CapacityHour = Record<Rate, number> & { at: string; slow: boolean | null };

export interface ModelCapacity {
  /** All names routed to exactly these servers. They count together and are saved together. */
  names: string[];
  /** Names that use only some of these servers. They are not counted. */
  partly_shared: string[];
  /** false while LiteLLM does not answer. Nothing can be saved then. */
  names_known: boolean;
  stored: StoredCapacity | null;
  measured: {
    run_id: string;
    measured_at: string;
    rates: Record<Rate, number>;
    /** null when it was measured with as many replicas as there are now. */
    scaling: { measured_replicas: number; replicas: number } | null;
  } | null;
  /** Up to when the records are in. null when there are none of any model. */
  until: string | null;
  days: number;
  first_token: number;
  recorded: {
    state: "none" | "few_records" | "mostly_slow" | "other_cause" | "never_busy" | "gap" | "proposed";
    /** Minutes of which it is known that they met the target. */
    met: number;
    rates: Record<Rate, number> | null;
    gap: { rate: Rate; held: number; slow_at: number } | null;
  };
  hours: CapacityHour[];
}

export interface WhatIf {
  requests: number;
  refused: number;
  /** How often the server became slow, and how often of these the limits were passed. */
  spells: number;
  over: number;
  /** Minutes of which it is known whether the server was slow. */
  judged: number;
}

export function draftOf(rates: Rates | null): Draft {
  const text = (rate: Rate) => rates?.[rate]?.toLocaleString("en-US") ?? "";
  // A model that writes nothing, as for embeddings, was recorded with 0. No limit can be 0.
  const cell = (rate: Rate) => (rates?.[rate] === 0 ? "" : text(rate));
  return { rpm: cell("rpm"), input_tpm: cell("input_tpm"), output_tpm: cell("output_tpm") };
}

export const badCells = (draft: Draft): Rate[] => RATES.filter((rate) => parseLimit(draft[rate]) === undefined);

/** null while a cell is no number. */
export function limitsOf(draft: Draft): Rates | null {
  const [rpm, input_tpm, output_tpm] = RATES.map((rate) => parseLimit(draft[rate]));
  return rpm === undefined || input_tpm === undefined || output_tpm === undefined ? null : { rpm, input_tpm, output_tpm };
}

export const sameLimits = (a: Rates | null, b: Rates | null) => RATES.every((rate) => (a?.[rate] ?? null) === (b?.[rate] ?? null));

/** Whether saving would change nothing. */
export const isSaved = (limits: Rates | null, firstToken: number, stored: StoredCapacity | null) =>
  sameLimits(limits, stored) && (!stored || (stored.everywhere && stored.first_token === firstToken));

/** null without a value, as nothing would have been refused. */
export function whatIfPath(names: string[], days: number, firstToken: number, limits: Rates | null): string | null {
  const set = RATES.filter((rate) => limits?.[rate]);
  if (!set.length) return null;
  const query = new URLSearchParams(names.map((name) => ["name", name]));
  query.set("days", String(days));
  query.set("first_token", String(firstToken));
  for (const rate of set) query.set(rate, String(limits?.[rate]));
  return `/api/admin/model-capacity/what-if?${query}`;
}

const HOUR = 3_600_000;

export interface Bar {
  at: number;
  /** Of the width of the chart, from 0 to 1. */
  x: number;
  width: number;
  value: number;
  slow: boolean | null;
}

export function barsOf(hours: CapacityHour[], rate: Rate, start: number, end: number): Bar[] {
  return hours.map((hour) => {
    const at = Date.parse(hour.at);
    return { at, x: (at - start) / (end - start), width: HOUR / (end - start), value: hour[rate], slow: hour.slow };
  });
}

/** 1, 2 or 5 with zeros, so that all bars and the line of the limit fit below. */
export function chartTop(bars: { value: number }[], limit: number | null): number {
  const most = bars.reduce((top, bar) => Math.max(top, bar.value), Math.max(1, limit ?? 0));
  const unit = 10 ** Math.floor(Math.log10(most));
  return [1, 2, 5, 10].map((n) => n * unit).find((top) => top >= most) ?? most;
}

/** What the limits would have refused is an estimate, so two digits say enough. */
export const about = (count: number) => (count < 100 ? count : Number(count.toPrecision(2)));

/** To a tenth of a percent. Not 0 when there is some, and not all when some is left. */
export function share(part: number, all: number): number {
  if (!part || !all) return 0;
  return part >= all ? 1 : Math.min(0.999, Math.max(0.001, Math.round((1000 * part) / all) / 1000));
}
