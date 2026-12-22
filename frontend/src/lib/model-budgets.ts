import type { RateLimitScope, RateLimitSubject } from "./model-rate-limits";

/** Stands in place of a model for the budget over all models together. */
export const ALL_MODELS = "*";

/** A monthly budget in dollars. Without an amount it is unlimited. */
export interface ModelBudget extends RateLimitSubject {
  id: string;
  model: string;
  scope: RateLimitScope;
  team_alias: string | null;
  key_alias: string | null;
  key_owner: string | null;
  budget: number | null;
  updated_by: string | null;
  updated_at: string | null;
}

/** What a subject spent on a model this month, and the budget for it if there is one. */
export interface BudgetRow {
  model: string;
  /** null where there is no single spend, as for every member of a team. */
  spent: number | null;
  budget: number | null;
  source: "default" | "team" | "exception" | null;
  rule_id: string | null;
}

/** A user's personal keys, a user's keys in a team, a key or a team. All models together come first. */
export interface BudgetSubject extends RateLimitSubject {
  scope: RateLimitScope;
  team_alias: string | null;
  key_alias: string | null;
  models: BudgetRow[];
}

export interface AppliedBudgetsOfMonth {
  month: string;
  /** The day the next month starts. */
  starts_again: string;
  subjects: BudgetSubject[];
}

const MOST = 1e9;

/** null is unlimited, undefined is not an amount. */
export function parseMoney(text: string): number | null | undefined {
  const digits = text.replace(/[,\s]/g, "");
  if (!digits) return null;
  const value = Number(digits.replace(/^\$/, ""));
  return /^\$?\d+(\.\d{1,2})?$/.test(digits) && value <= MOST ? value : undefined;
}

/** Dollars and cents, rounded down: $49.999 of $50.00 is not used up yet. */
export function money(value: number): string {
  if (value > 0 && value < 0.01) return "<$0.01";
  // The small addition is for amounts like 1.15, which are stored as a little less.
  const cents = Math.floor(value * 100 + 1e-6);
  return `$${(cents / 100).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

/** Whether the gateway blocks because of this budget. */
export function isUsedUp({ spent, budget }: BudgetRow): boolean {
  return budget !== null && spent !== null && spent >= budget;
}

/** The budgets on a page, each with its model and subject. */
export function rulesOf(subjects: BudgetSubject[]) {
  return subjects.flatMap(({ scope, team_id, user_id, key_hash, models }) =>
    models.filter((x) => x.rule_id).map(({ model, budget }) => ({ model, scope, team_id, user_id, key_hash, budget })),
  );
}

/** Whether anything is limited. A subject can also have nothing but "unlimited" exceptions. */
export function hasBudget(subject?: BudgetSubject): boolean {
  return !!subject?.models.some((x) => x.budget !== null);
}

/** The budgets of a team and of the user in it side by side, if there are any. */
export function budgetsInTeam(subjects: BudgetSubject[]): { model: string; team?: BudgetRow; team_user?: BudgetRow }[] {
  if (!subjects.some(hasBudget)) return [];
  const row = (scope: RateLimitScope, model: string) => subjects.find((x) => x.scope === scope)?.models.find((x) => x.model === model);
  return [...new Set(subjects.flatMap((x) => x.models.map((y) => y.model)))]
    .sort((a, b) => Number(b === ALL_MODELS) - Number(a === ALL_MODELS) || a.localeCompare(b))
    .map((model) => ({ model, team: row("team", model), team_user: row("team_user", model) }));
}

/** How LiteLLM's own budget is shown: as ever, as the old one beside a new one, or not at all, since "unlimited" beside a budget would confuse. */
export function oldBudget(max: number | null, subject?: BudgetSubject): "only" | "beside" | "hidden" {
  if (!hasBudget(subject)) return "only";
  return max === null ? "hidden" : "beside";
}
