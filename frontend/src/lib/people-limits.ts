import type { Window } from "./budget-periods";

/** Those near the end of a budget, those who used one up, and those with values of their own. */
export const STATES = ["near", "used_up", "own"] as const;
export type PeopleState = (typeof STATES)[number];

/** A budget of a person with where it comes from. Without a budget it is what was spent this month. */
export interface PersonBudget {
  spent: number;
  budget: number | null;
  period: string | null;
  /** null for a budget of LiteLLM whose period is not known here. */
  window: Window | null;
  source: "own" | "group" | "default" | "litellm" | null;
  group: string | null;
  /** The end of the period for which it is raised. */
  raised_until: string | null;
}

/** Someone with personal keys. The budget is the fullest one, as that is the one that stops them first. */
export interface PersonRow extends PersonBudget {
  user_id: string;
  name: string | null;
  /** Whether the portal has a page about them. Not of those who never signed in. */
  has_page: boolean;
  /** Whether they may use personal keys at all. */
  access: boolean;
  /** Whether any value is their own. */
  own: boolean;
  /** What the budget is for: a model, or "*" for all of them. */
  model: string;
  /** Spent of the budget. null without one, and for a budget of nothing. */
  share: number | null;
  tpm: number | null;
  rpm: number | null;
}

export type PeopleCounts = Record<PeopleState, number>;

/** What the list is asked for. It is kept in the address. */
export interface PeopleAsked {
  state: PeopleState | "";
  group: string;
  search: string;
  page: number;
}

export function peopleAsked(address: URLSearchParams): PeopleAsked {
  const page = Number(address.get("page"));
  return {
    state: STATES.find((x) => x === address.get("state")) ?? "",
    group: address.get("group") ?? "",
    search: address.get("q")?.trim() ?? "",
    page: Number.isInteger(page) && page > 0 ? page : 1,
  };
}

/** The address with a part of it changed. Another list starts on its first page. */
export function withPeopleAsked(address: string, change: Partial<PeopleAsked>): string {
  const query = new URLSearchParams(address);
  const { state, group, search, page } = { ...peopleAsked(query), page: 1, ...change };
  for (const [name, value] of Object.entries({ state, group, q: search, page: page > 1 ? String(page) : "" })) {
    if (value) query.set(name, value);
    else query.delete(name);
  }
  return query.toString();
}

/** In percent, rounded down: 99.9% is not used up yet. */
export const percentOf = (share: number) => Math.floor(share * 100 + 1e-9);

/** Whether a budget is used up or nearly so, by the same bounds as the backend counts with. */
export function fullness(share: number | null): "used_up" | "near" | null {
  if (share === null || share < 0.8) return null;
  return share < 1 ? "near" : "used_up";
}
