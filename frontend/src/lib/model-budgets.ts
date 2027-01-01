import { fromLitellm, type Window } from "./budget-periods";
import type { RateLimitScope, RateLimitSubject } from "./model-rate-limits";

/** Stands in place of a model for the budget over all models together. */
export const ALL_MODELS = "*";

/** What a subject spent on a model, and the budget for it if there is one. */
export interface BudgetRow {
  model: string;
  /** null where there is no single spend, as for every member of a team. */
  spent: number | null;
  budget: number | null;
  /** How often the budget starts again, and what the spend adds up over: a month without a budget. */
  period: string | null;
  window: Window;
  source: "default" | "team" | "exception" | null;
  rule_id: string | null;
  /** The end of the period for which a person's budget is raised. */
  raised_until?: string | null;
  /** Of the total: the models that it leaves out. */
  without: string[];
}

/** A user's personal keys, a user's keys in a team, a key or a team. All models together come first. */
export interface BudgetSubject extends RateLimitSubject {
  scope: RateLimitScope;
  team_alias: string | null;
  key_alias: string | null;
  models: BudgetRow[];
}

export interface AppliedBudgets {
  subjects: BudgetSubject[];
}

/** LiteLLM is told this amount for "no limit". */
const MOST = 1e9;

/** null is unlimited, undefined is not an amount. */
export function parseMoney(text: string): number | null | undefined {
  const digits = text.replace(/[,\s]/g, "");
  if (!digits) return null;
  const value = Number(digits.replace(/^\$/, ""));
  return /^\$?\d+(\.\d{1,2})?$/.test(digits) && value < MOST ? value : undefined;
}

/** Dollars and cents, rounded down: $49.999 of $50.00 is not used up yet. Less than a cent is shown as one, so that it is not nothing. */
export function money(value: number): string {
  if (value > 0 && value < 0.01) return "$0.01";
  // The small addition is for amounts like 1.15, which are stored as a little less.
  const cents = Math.floor(value * 100 + 1e-6);
  return `$${(cents / 100).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

/** Whether the gateway blocks because of this budget. */
export function isUsedUp({ spent, budget }: Pick<BudgetRow, "spent" | "budget">): boolean {
  return budget !== null && spent !== null && spent >= budget;
}

/** What a page lists: the total with the budgets in it, then what the total leaves out. A model that the user
 *  cannot call is only named there if something was spent on it. */
export function budgetRows(rows: BudgetRow[], mayCall: (model: string) => boolean): [BudgetRow[], BudgetRow[]] {
  const total = rows.filter((x) => x.model === ALL_MODELS);
  const models = rows.filter((x) => x.model !== ALL_MODELS);
  const isOutside = (x: BudgetRow) => total.some((all) => all.without.includes(x.model));
  return [[...total, ...models.filter((x) => x.budget !== null && !isOutside(x))], models.filter((x) => isOutside(x) && (!!x.spent || mayCall(x.model)))];
}

/** Whether anything is limited. A subject can also have nothing but "unlimited" exceptions. */
export function hasBudget(subject?: BudgetSubject): boolean {
  return !!subject?.models.some((x) => x.budget !== null);
}

/** How LiteLLM's own budget is shown: as ever, as the old one beside a new one, or not at all.
 *  "Unlimited" beside a budget would confuse, and so would the same amount twice, as long as it does not block by itself. */
export function oldBudget(litellm: { max_budget: number | null; spend: number; budget_duration?: string | null }, subject?: BudgetSubject): "only" | "beside" | "hidden" {
  if (!subject || !hasBudget(subject)) return "only";
  const max = litellm.max_budget;
  if (max === null) return "hidden";
  // A person's budget is not kept the same in LiteLLM, which counts their team keys too.
  const total = subject.scope === "user" ? undefined : subject.models.find((x) => x.model === ALL_MODELS);
  const same = total !== undefined && total.budget !== null && Math.abs(total.budget - max) < 0.005 && fromLitellm(litellm.budget_duration) === total.period;
  return same && (litellm.spend < max || isUsedUp(total)) ? "hidden" : "beside";
}
