import type { Window } from "./budget-periods";
import { isUsedUp } from "./model-budgets";
import { fullness, percentOf } from "./people-limits";

/** What a team or the user in it spent over all models, and the budget that stops them first. */
export interface HeldSpend {
  spent: number;
  budget: number | null;
  /** How often it starts again. null where it never does. */
  period: string | null;
  /** null where it never starts again, or when is not known. */
  window: Window | null;
}

/** For the card of a team in the list of the user's teams. */
export interface TeamSpend {
  team_id: string;
  team: HeldSpend;
  /** The user's keys in this team only. */
  me: HeldSpend;
  my_keys: number;
}

/** How full a budget is, for a bar and its color. null without a budget. */
export function filled({ spent, budget }: Pick<HeldSpend, "spent" | "budget">) {
  if (budget === null) return null;
  const share = isUsedUp({ spent, budget }) ? 1 : spent / budget;
  return { percent: percentOf(share), state: fullness(share) };
}
