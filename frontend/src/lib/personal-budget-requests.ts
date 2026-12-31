import { parseMoney } from "./model-budgets";
import type { PersonBudget } from "./people-limits";

/** "expired" was asked for one period only, and that period is over. */
export const STATUSES = ["pending", "approved", "rejected", "cancelled", "expired"] as const;
export type RequestStatus = (typeof STATUSES)[number];

/** Someone asks for a larger budget of their personal keys, over all models. */
export interface PersonalRequest {
  id: string;
  user_id: string;
  budget: number;
  /** Of the budget when it was sent. The amount is for that much time. */
  period: string;
  /** Until the period ends, or for good. */
  once: boolean;
  ends_at: string | null;
  message: string;
  status: RequestStatus;
  /** What was given, which may be something else than what was asked for. */
  approved: { budget: number; once: boolean } | null;
  reviewed_by: string | null;
  comment: string | null;
  created_at: string;
  reviewed_at: string | null;
}

/** For whoever answers it. What applies now is known only while the request waits. */
export interface AskedRequest extends PersonalRequest {
  name: string | null;
  /** Whether the portal has a page about them. */
  has_page: boolean;
  now: PersonBudget | null;
  /** Other budgets that are used up, which this request does not raise. */
  blocked_by: { models: string[]; old: boolean } | null;
}

export interface MyPersonalRequests {
  enabled: boolean;
  max_budget: number | null;
  requests: PersonalRequest[];
}

export const waitingOf = <T extends Pick<PersonalRequest, "status">>(requests: T[] | undefined): T | undefined => requests?.find((x) => x.status === "pending");

export interface TypedAmount {
  amount: number | null;
  problem: "number" | "tooLittle" | "tooMuch" | null;
}

export function amountOf(text: string, { least, most }: { least: number | null; most: number | null }): TypedAmount {
  const amount = parseMoney(text);
  if (amount === null) return { amount: null, problem: null };
  if (!amount) return { amount: null, problem: "number" };
  if (least !== null && amount <= least) return { amount: null, problem: "tooLittle" };
  if (most !== null && amount > most) return { amount: null, problem: "tooMuch" };
  return { amount, problem: null };
}

/** What a new amount has to exceed. While the budget is raised, what applies for good is not known here, and the server compares. */
export const leastOf = (now: Pick<PersonBudget, "budget" | "raised_until"> | null, once: boolean): number | null => (now && (once || !now.raised_until) ? now.budget : null);

/** The period of the budget now, if it is another one than the request is about. Such a request can only be rejected. */
export function changedPeriod({ period, now }: Pick<AskedRequest, "period" | "now">): string | null {
  const counts = now?.source && now.source !== "litellm";
  return counts && now.period !== period ? now.period : null;
}

/** What the list is asked for. It is kept in the address. An empty status asks for every one. */
export interface RequestsAsked {
  status: RequestStatus | "";
  search: string;
  page: number;
}

/** Without a status in the address, those that wait for an answer. */
export function requestsAsked(address: URLSearchParams): RequestsAsked {
  const page = Number(address.get("page"));
  const status = address.get("status");
  return {
    status: status === "all" ? "" : (STATUSES.find((x) => x === status) ?? "pending"),
    search: address.get("q")?.trim() ?? "",
    page: Number.isInteger(page) && page > 0 ? page : 1,
  };
}

/** The address with a part of it changed. Another list starts on its first page. */
export function withRequestsAsked(address: string, change: Partial<RequestsAsked>): string {
  const query = new URLSearchParams(address);
  const { status, search, page } = { ...requestsAsked(query), page: 1, ...change };
  for (const [name, value] of Object.entries({ status: status || "all", q: search, page: page > 1 ? String(page) : "" })) {
    if (value) query.set(name, value);
    else query.delete(name);
  }
  return query.toString();
}
