import { parseLimit } from "./model-rate-limits";

export const RATES = ["rpm", "input_tpm", "output_tpm"] as const;
export type Rate = (typeof RATES)[number];
export type Rates = Record<Rate, number | null>;
export type Draft = Record<Rate, string>;

/** The seconds until the first token that can be asked for, and the days to look back. */
export const TARGETS = [1, 2, 3, 5, 10, 20, 30, 60];
export const PERIODS = [1, 3, 7, 14, 30];

/** What the values are for: one replica, a set of both pools, or null for the whole model. */
export type Basis = { aggregated: number } | { prefill: number; decode: number } | null;
/** The replicas that are ready, of each pool. */
export type Ready = NonNullable<Basis>;

/** What was saved last for one of the names. `everywhere` is false while another of them has other values or none. */
export type StoredCapacity = Rates & { first_token: number; basis: Basis; deployment_id: string | null; updated_by: string | null; updated_at: string; everywhere: boolean };

/** What the requests behind a value looked like, on average. */
export interface Shape {
  /** With those read from the cache. */
  input_tokens: number;
  output_tokens: number;
  /** How much of the input was read from the cache, from 0 to 1. null when nobody knows. */
  cached: number | null;
}

/** The busiest minute of an hour, for each rate by itself. `slow` is null when nothing of it tells. */
export type CapacityHour = Record<Rate, number> & { at: string; slow: boolean | null };

export interface ModelCapacity {
  /** All names routed to exactly these servers. They count together and are saved together. */
  names: string[];
  /** Names that use only some of these servers. They are not counted. */
  partly_shared: string[];
  /** false while LiteLLM does not answer. Nothing can be saved then. */
  names_known: boolean;
  basis: Basis;
  /** The only one behind these names. null when there is none or more, and the values are for the whole model. */
  deployment: { id: string; name: string; ready: Ready } | null;
  /** How many times `basis` is ready now. */
  running: number | null;
  stored: StoredCapacity | null;
  measured: {
    run_id: string;
    measured_at: string;
    rates: Rates;
    input_unknown: "replayed" | "cached" | "pd" | null;
    shape: Shape | null;
    /** Who said how much was cached. "load" is what the requests had in common, the most there can be. */
    cached_from: "requests" | "server" | "load" | null;
    /** How many times as long the input is now. null when about the same. */
    input_times: number | null;
  } | null;
  /** Up to when the records are in. null when there are none of any model. */
  until: string | null;
  days: number;
  first_token: number;
  /** false where a P/D deployment reports all of its input as cached. */
  input_known: boolean;
  /** When the replicas began to be written down, if there are requests from before. */
  since: string | null;
  /** Minutes with requests that are not used, as the replicas are not known. */
  left_out: number;
  /** Minutes with requests that are not used, as it is known that no replica could take them. */
  without_replicas: number;
  recorded: {
    state: "none" | "few_records" | "mostly_slow" | "other_cause" | "never_busy" | "gap" | "proposed";
    /** Minutes of which it is known that they met the target. */
    met: number;
    rates: Rates | null;
    gap: { rate: Rate; held: number; slow_at: number } | null;
    shape: Shape | null;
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

const POOLS = ["aggregated", "prefill", "decode"] as const;

export const sameBasis = (a: Basis, b: Basis) => {
  const count = (basis: Basis, pool: (typeof POOLS)[number]) => (basis as Partial<Record<string, number>> | null)?.[pool];
  return POOLS.every((pool) => count(a, pool) === count(b, pool));
};

/** The message that names what the values are for. */
export function basisMessage(basis: Basis): [key: "wholeModel" | "perReplica" | "perSet", values: Record<string, number>] {
  if (!basis) return ["wholeModel", {}];
  return "aggregated" in basis ? ["perReplica", {}] : ["perSet", { prefill: basis.prefill, decode: basis.decode }];
}

/** What the form starts from. A value for something else means another amount, so it does not. */
export const startOf = ({ stored, basis }: Pick<ModelCapacity, "stored" | "basis">) => (stored && sameBasis(stored.basis, basis) ? stored : null);

/** What the replicas take together, without decimals. Not limited stays not limited. */
export function totalOf(limits: Rates | null, running: number): Rates {
  // A third of a set times three is a little below one.
  const total = (rate: Rate) => (limits?.[rate] ? Math.floor(Number((limits[rate] * running).toFixed(6))) : null);
  return { rpm: total("rpm"), input_tpm: total("input_tpm"), output_tpm: total("output_tpm") };
}

/** Why there is nothing to judge by, as the message for it. */
export function nothingBecause({ until, since, left_out, without_replicas }: Pick<ModelCapacity, "until" | "since" | "left_out" | "without_replicas">) {
  if (!until) return "noRecords";
  if (without_replicas) return "noReplicas";
  if (!left_out) return "noRequests";
  return since ? "replicasUnknownSince" : "replicasUnknown";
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
export const isSaved = (limits: Rates | null, firstToken: number, stored: StoredCapacity | null, basis: Basis, deployment: string | null) =>
  sameLimits(limits, stored) && (!stored || (stored.everywhere && stored.first_token === firstToken && stored.deployment_id === deployment && sameBasis(stored.basis, basis)));

/** null without a value, as nothing would have been refused. */
export function whatIfPath(
  { names, basis, deployment }: Pick<ModelCapacity, "names" | "basis"> & { deployment: { id: string } | null },
  days: number,
  firstToken: number,
  limits: Rates | null,
): string | null {
  const set = RATES.filter((rate) => limits?.[rate]);
  if (!set.length) return null;
  const query = new URLSearchParams(names.map((name) => ["name", name]));
  if (deployment) {
    query.set("deployment", deployment.id);
    query.set("basis", JSON.stringify(basis));
  }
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

/** To a percent. Not 0 when there is some, and not all when some is left. */
export const wholePercent = (part: number) => (part <= 0 || part >= 1 ? Math.round(part) : Math.min(0.99, Math.max(0.01, Math.round(100 * part) / 100)));

/** To a tenth of a percent. Not 0 when there is some, and not all when some is left. */
export function share(part: number, all: number): number {
  if (!part || !all) return 0;
  return part >= all ? 1 : Math.min(0.999, Math.max(0.001, Math.round((1000 * part) / all) / 1000));
}
