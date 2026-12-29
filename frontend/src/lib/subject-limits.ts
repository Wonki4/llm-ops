import { countsDays, draftOf, MONTH, periodOf, type PeriodDraft, type Window } from "./budget-periods";
import { ALL_MODELS, parseMoney } from "./model-budgets";
import { parseLimit, type RateLimitScope, type RateLimitSubject } from "./model-rate-limits";

/** One model of a subject, or `*` for all of them together. */
export interface LimitRow {
  model: string;
  /** false when the subject may no longer call the model. */
  usable: boolean;
  /** Without a price nothing adds up. */
  priced: boolean;
  /** null where there is no single spend, as for each member of a team. */
  spent: number | null;
  budget: number | null;
  /** How often the budget starts again. null without a budget, and for one of LiteLLM with none that can be chosen here. */
  period: string | null;
  /** What the spend adds up over: a month where there is no budget. */
  window: Window;
  /** Whether the budget is the subject's own, and what applies without it. */
  own_budget: boolean;
  /** The access group it comes from. null for an own one and for the default. */
  budget_from: string | null;
  other_budget: number | null;
  other_period: string | null;
  tpm: number | null;
  rpm: number | null;
  own_rate: boolean;
  tpm_from: string | null;
  rpm_from: string | null;
  other_tpm: number | null;
  other_rpm: number | null;
  /** Whether the total of all models leaves the model out. The mark comes with the budget, from the same place. */
  outside_total: boolean;
  other_outside_total: boolean;
  /** Only of the total: the models that it leaves out. */
  without?: string[];
  /** More than the budget until its period ends. Only people have one. */
  raise: { budget: number; until: string } | null;
  /** What LiteLLM applies besides: TPM and RPM, and a budget for all models. null for defaults and groups. */
  litellm: LitellmBudget | LitellmRate | null;
}

export interface LitellmRate {
  tpm: number | null;
  rpm: number | null;
}

export interface LitellmBudget extends LitellmRate {
  budget: number | null;
  spent: number | null;
  /** In LiteLLM's own words where it cannot be chosen here. null never starts again. */
  period: string | null;
  /** "only": no new budget applies, so this is the budget. "differs": it can block apart from the new one. */
  state: "none" | "only" | "same" | "differs";
  /** Whether it is the subject's own, so that giving up the own values removes it. */
  own: boolean;
  /** The periods for which it forgets within minutes what it holds as spent. A number of days is "1d", as both start today. */
  restarts: string[];
}

/** The budgets and limits of one subject. All three ids empty is the default of its kind. The name of a group is in team_id. */
export interface LimitsTable {
  scope: RateLimitScope | "group";
  team_id: string;
  user_id: string;
  key_hash: string;
  name: string;
  editable: boolean;
  /** A raise for a time of the budget over all models. */
  boost: { budget: number; expires_at: string } | null;
  /** Of a personal key: what the total of its owner leaves out. One set for the key itself leaves out nothing. */
  left_out: string[];
  /** What LiteLLM holds every personal key to besides, over all models. null when only the gateway counts. */
  per_key: { tpm: number; rpm: number } | null;
  rows: LimitRow[];
}

/** A member of a team who does not only follow the values of each member. */
export interface OwnMember {
  user_id: string;
  name: string | null;
  spent: number;
  /** Over all models, as TPM and RPM are. */
  budget: number | null;
  period: string | null;
  window: Window;
  tpm: number | null;
  rpm: number | null;
  /** How many models have a value of their own. */
  models: number;
  boost: LimitsTable["boost"];
}

/** Someone with new budgets or limits of their own. A team member without a user is each member alike. */
export interface OwnSubject extends RateLimitSubject {
  scope: RateLimitScope;
  team_alias: string | null;
  /** Of the person. */
  name: string | null;
  key_alias: string | null;
  key_owner: string | null;
  /** How many models have a value of their own, and whether there is a budget over all of them. */
  models: number;
  total: boolean;
  /** What applies over all models, and whether it is the subject's own. */
  budget: number | null;
  period: string | null;
  own_budget: boolean;
  tpm: number | null;
  rpm: number | null;
  own_rate: boolean;
}

/** The page where the values of a subject are changed. The key of a system has none. */
export function settingsOf({ scope, team_id, user_id, key_owner }: Pick<OwnSubject, "scope" | "team_id" | "user_id" | "key_owner">): string | null {
  if (scope === "team" || scope === "team_user") return `/admin/teams/${encodeURIComponent(team_id)}?tab=budget`;
  const person = scope === "key" ? key_owner : user_id;
  return person && `/admin/users/${encodeURIComponent(person)}?tab=${scope === "key" ? "keys" : "personal"}`;
}

export interface RaiseChange {
  model: string;
  budget: number;
}

/** The budget as long as it is raised. */
export const raisedAmount = (row: LimitRow): number | null => (row.budget === null ? null : (row.raise?.budget ?? row.budget));

export const raisableRows = (rows: LimitRow[]) => rows.filter((row) => row.budget !== null);

/** The amounts typed that are none, or no more than the budget. */
export function tooLittle(rows: LimitRow[], typed: Record<string, string>): string[] {
  return raisableRows(rows).flatMap((row) => {
    const amount = parseMoney(typed[row.model] ?? "");
    return amount === undefined || (amount !== null && amount <= (row.budget ?? 0)) ? [row.model] : [];
  });
}

/** The raises to save. An empty field changes nothing. */
export function raisesOf(rows: LimitRow[], typed: Record<string, string>): RaiseChange[] {
  return raisableRows(rows).flatMap((row) => {
    const budget = parseMoney(typed[row.model] ?? "");
    return budget && budget > (row.budget ?? 0) && budget !== row.raise?.budget ? [{ model: row.model, budget }] : [];
  });
}

/** Why a person's budgets cannot be raised until their period ends, or why it would not help. */
export function whyNoRaise(rows: LimitRow[]): "unlimited" | "onlyOld" | "oldUsedUp" | null {
  const old = rows[0] && litellmBudget(rows[0]);
  if (old && old.budget && (old.spent ?? 0) >= old.budget) return "oldUsedUp";
  if (raisableRows(rows).length) return null;
  return old?.budget != null ? "onlyOld" : "unlimited";
}

export interface LimitChange {
  model: string;
  budget?: number | null;
  /** Only with a budget that is an amount. */
  period?: string;
  tpm?: number | null;
  rpm?: number | null;
  outside_total?: boolean;
  reset?: true;
}

export interface RowDraft {
  budget: string;
  period: PeriodDraft;
  tpm: string;
  rpm: string;
  /** Leave the model out of the total. */
  outside: boolean;
  /** Give up the subject's own values. */
  reset: boolean;
}

/** What is typed, with the rows it was started from. The table may be read again meanwhile, and only what was typed is saved. */
export interface Edit {
  rows: LimitRow[];
  values: Record<string, RowDraft>;
}

const asText = (value: number | null) => value?.toLocaleString("en-US") ?? "";

/** A budget that is new here is for a month until someone chooses. */
const startOf = (row: LimitRow): RowDraft => ({
  budget: asText(row.budget),
  period: draftOf(row.budget === null ? MONTH : row.period),
  tpm: asText(row.tpm),
  rpm: asText(row.rpm),
  outside: row.outside_total,
  reset: false,
});

export function startEdit(rows: LimitRow[]): Edit {
  return { rows, values: Object.fromEntries(rows.map((row) => [row.model, startOf(row)])) };
}

/** The edit with one model more. */
export function withRow({ rows, values }: Edit, row: LimitRow): Edit {
  return { rows: [...rows, row], values: { ...values, [row.model]: startOf(row) } };
}

/** What the inputs of a row say. A cell nobody typed in keeps its value, also one that could not be typed. undefined is no number. */
function typed(row: LimitRow, draft: RowDraft) {
  const start = startOf(row);
  const budget = draft.budget === start.budget ? row.budget : parseMoney(draft.budget);
  const period = periodOf(draft.period);
  return {
    budget,
    // Nothing starts again without a budget. One that never did does so every month once its amount changes.
    period: budget === null ? null : period === null && budget !== row.budget ? MONTH : period,
    tpm: draft.tpm === start.tpm ? row.tpm : parseLimit(draft.tpm),
    rpm: draft.rpm === start.rpm ? row.rpm : parseLimit(draft.rpm),
  };
}

/** The cells that hold no number, as "model cell". */
export function badCells({ rows, values }: Edit): string[] {
  return rows.flatMap((row) => {
    const cells = values[row.model].reset ? {} : typed(row, values[row.model]);
    return Object.entries(cells).flatMap(([cell, value]) => (value === undefined ? [`${row.model} ${cell}`] : []));
  });
}

/** The rows to save, once there are no bad cells. A value nobody changed keeps following the default. */
export function changesOf({ rows, values }: Edit): LimitChange[] {
  return rows.flatMap((row): LimitChange[] => {
    if (values[row.model].reset) return [{ model: row.model, reset: true }];
    const { budget, period, tpm, rpm } = typed(row, values[row.model]);
    const change = {
      ...((budget !== row.budget || period !== row.period) && { budget, ...(period && { period }) }),
      ...((tpm !== row.tpm || rpm !== row.rpm) && { tpm, rpm }),
      ...(values[row.model].outside !== row.outside_total && { outside_total: values[row.model].outside }),
    };
    return Object.keys(change).length ? [{ model: row.model, ...change }] : [];
  });
}

export function litellmBudget(row: LimitRow): LitellmBudget | null {
  return row.model === ALL_MODELS ? (row.litellm as LitellmBudget | null) : null;
}

/** Only personal keys have a total that can leave a model out. */
export const canTakeOut = ({ scope }: Pick<LimitsTable, "scope">, { model }: LimitRow) => model !== ALL_MODELS && (scope === "user" || scope === "group");

/** All models together, each model something is set for, and what the total leaves out. An own "no limit" is set, as it keeps the default from applying. */
export function listedRows(rows: LimitRow[]): LimitRow[] {
  const outside = leftOut(rows);
  return rows.filter((row) => row.model === ALL_MODELS || row.own_budget || row.own_rate || outside.includes(row) || [row.budget, row.tpm, row.rpm, row.litellm].some((x) => x !== null));
}

/** The models that the total of all models leaves out, by the table or by what is chosen while it is edited. */
export function leftOut([total, ...models]: LimitRow[], drafts?: Record<string, RowDraft>): LimitRow[] {
  return models.filter((row) => {
    const draft = drafts?.[row.model];
    const marked = draft ? (draft.reset ? row.other_outside_total : draft.outside) : row.outside_total;
    // The total of a key goes by the marks of its owner, which the rows of the key do not have.
    return marked || (!row.outside_total && !!total.without?.includes(row.model));
  });
}

/** A rate in words, without what has no limit. */
export function limitsText(rate: LitellmRate | null): string {
  const parts = [["TPM", rate?.tpm], ["RPM", rate?.rpm]] as const;
  return parts.flatMap(([name, value]) => (value == null ? [] : `${name} ${value.toLocaleString("en-US")}`)).join(", ");
}

/** TPM or RPM to send along with a budget. Null leaves it as it is: sent again, a common value would become the member's own. */
export function changedRate(typed: string, now: number | null): number | null {
  const text = typed.trim();
  return text === "" || Number(text) === now ? null : Number(text);
}

/** What holds where LiteLLM and the gateway each have a rate. Null is no limit. */
export function lowerRate(one: number | null, other: number | null): number | null {
  return one === null || other === null ? (one ?? other) : Math.min(one, other);
}

/** Whether someone typed more than the most they may. Null is no such number. */
export function aboveMost(typed: string, most: number | null): boolean {
  return typed !== "" && most !== null && Number(typed) > most;
}

/** Whether the row has values of the subject's own, here or only in LiteLLM. */
export function canGiveUp(row: LimitRow): boolean {
  return row.own_budget || row.own_rate || !!litellmBudget(row)?.own;
}

/** LiteLLM's budget where it says something the total does not: another amount, or another spend of the same one. */
export function besideTotal(row: LimitRow): { budget: number; spent: number | null; period: string | null } | null {
  const old = litellmBudget(row);
  if (!old || old.budget === null || old.state === "same") return null;
  if (old.state === "only" && (old.spent === null || Math.abs(old.spent - (row.spent ?? 0)) < 0.01)) return null;
  return { budget: old.budget, spent: old.spent, period: old.period };
}

/** TPM or RPM of LiteLLM that count apart from the ones here. Over all models it has the same ones, unless they were changed elsewhere. */
export function besideRate(row: LimitRow, kind: "tpm" | "rpm"): number | null {
  const old = row.litellm?.[kind] ?? null;
  return row.model === ALL_MODELS && old === row[kind] ? null : old;
}

/** LiteLLM takes the new amount too, but has counted since its own start: this much is already used up there.
 *  It starts again when the new period began later than its own. A person's budget stays as it is there, and defaults are not kept there. */
export function blockedUntilReset(row: LimitRow, draft: RowDraft, scope: LimitsTable["scope"]): boolean {
  const old = scope === "user" || (draft.reset && scope !== "team_user") ? null : litellmBudget(row);
  const next = draft.reset ? { budget: row.other_budget, period: row.other_period } : typed(row, draft);
  if (!old?.spent || !next.budget || !next.period || old.spent < next.budget) return false;
  if (next.budget === row.budget && next.period === row.period) return false;
  if (draft.reset || !countsDays(next.period)) return !old.restarts.includes(next.period);
  return next.period === old.period || !old.restarts.includes("1d");
}
