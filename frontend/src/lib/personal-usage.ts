// What the personal page says about budget and spend. Read from LiteLLM v1.102.0:
// - The user row's `spend` grows with every key that carries the user's id, team keys included.
// - The user row's `max_budget` is compared with that sum, and only team-less keys are refused
//   once it is reached (unless `general_settings.apply_user_budget_to_team_keys` is set).
// - A `spend` counter is set back to zero only on a row that has a `budget_duration`.

interface SpendRow {
  spend: number;
}

export interface PersonalBudget {
  /** The user row's spend: what the limit is compared with. */
  spend: number;
  maxBudget: number | null;
  /** 0–100, how full the limit is; 0 without a limit. */
  percent: number;
  /** null without a limit. */
  remaining: number | null;
  /** Personal-key requests are refused from here on. */
  exceeded: boolean;
}

const cents = (value: number) => Math.round(value * 100) / 100;

export function personalBudget(me: { spend?: number; max_budget?: number | null } | undefined): PersonalBudget {
  const spend = me?.spend ?? 0;
  const maxBudget = me?.max_budget ?? null;
  if (maxBudget === null) return { spend, maxBudget, percent: 0, remaining: null, exceeded: false };
  const exceeded = spend >= maxBudget;
  return {
    spend,
    maxBudget,
    percent: exceeded ? 100 : Math.round((spend / maxBudget) * 1000) / 10,
    remaining: exceeded ? 0 : cents(maxBudget - spend),
    exceeded,
  };
}

/** The user's keys without a team. */
export function personalKeys<K extends { team_id: string | null }>(keys: K[] | undefined): K[] {
  return (keys ?? []).filter((key) => !key.team_id);
}

export function sumSpend(rows: SpendRow[]): number {
  return cents(rows.reduce((sum, row) => sum + row.spend, 0));
}

/** Over what stretch a spend counter runs: back to zero each cycle, or adding up since the row was made. */
export type SpendWindow = { kind: "cumulative" } | { kind: "cycle"; duration: string; resetAt: string | null };

export function spendWindow(
  row: { budget_duration?: string | null; budget_reset_at?: string | null } | undefined,
): SpendWindow {
  if (!row?.budget_duration) return { kind: "cumulative" };
  return { kind: "cycle", duration: row.budget_duration, resetAt: row.budget_reset_at ?? null };
}
