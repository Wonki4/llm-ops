// Which model answers a call to another one, by what its input is: the form a super admin fills in.

import { parseLimit } from "@/lib/model-rate-limits";

export type Step = { up_to: number | null; model: string };
/**
 * `media` is for requests with an image or a file. null: they follow `text` like all others.
 * `count_on_server`: the server of the called model counts the tokens. Otherwise the gateway guesses by the characters.
 */
export type Steps = { text: Step[]; media: Step[] | null; count_on_server: boolean };

export type Caution = { model: string } & (
  | { kind: "teams" | "people"; count: number }
  | { kind: "groups"; groups: string[] }
  | { kind: "over_limit"; up_to: number; max_input: number }
  | { kind: "too_small"; above: number; max_input: number }
  | { kind: "mode"; mode: string; called_mode: string }
  | { kind: "not_for_images" | "images_lost" | "no_tools" | "gone" | "unused" | "not_counted" }
);

export type InputRules = {
  rule: (Steps & { updated_by: string | null; updated_at: string }) | null;
  /** The other models whose rule calls this one. */
  called_by: string[];
  /** All that can be chosen. null: LiteLLM did not answer. */
  models: string[] | null;
  /** How many tokens of input a model takes, where LiteLLM knows it. An older backend does not say it. */
  max_input?: Record<string, number>;
  cautions: Caution[];
};

/** As it is typed. The last row of a list takes all that is longer, so its number is never read. */
export type Row = { upTo: string; model: string };
export type List = "text" | "media";
export type Draft = { text: Row[]; media: Row[] | null; countOnServer: boolean };
export type Problem = "noNumber" | "notHigher" | "noModel" | "unknownModel" | "sameModel" | "oneModel";

export const MOST_ROWS = 5;
const MOST_TOKENS = 1e9;

const tokens = (typed: string) => {
  const value = parseLimit(typed);
  return value && value < MOST_TOKENS ? value : null;
};

const rowsOf = (steps: Step[]): Row[] => steps.map((step) => ({ upTo: step.up_to?.toLocaleString("en-US") ?? "", model: step.model }));

export function draftOf(model: string, rule: Steps | null): Draft {
  if (!rule) return { text: [{ upTo: "", model }, { upTo: "", model: "" }], media: null, countOnServer: false };
  return { text: rowsOf(rule.text), media: rule.media && rowsOf(rule.media), countOnServer: !!rule.count_on_server };
}

export function stepsOf(draft: Draft): Steps {
  const steps = (rows: Row[]) => rows.map((row, i) => ({ up_to: i < rows.length - 1 ? tokens(row.upTo) : null, model: row.model.trim() }));
  return { text: steps(draft.text), media: draft.media && steps(draft.media), count_on_server: draft.countOnServer };
}

export function isSaved(draft: Draft, rule: Steps | null): boolean {
  if (!rule) return false;
  const same = (a: Step[] | null, b: Step[] | null) =>
    a?.length === b?.length && (a ?? []).every((step, i) => step.up_to === b?.[i].up_to && step.model === b?.[i].model);
  const steps = stepsOf(draft);
  return same(steps.text, rule.text) && same(steps.media, rule.media) && steps.count_on_server === !!rule.count_on_server;
}

export const setRow = (rows: Row[], at: number, change: Partial<Row>) => rows.map((row, i) => (i === at ? { ...row, ...change } : row));
export const addRow = (rows: Row[]) => (rows.length < MOST_ROWS ? [...rows, { upTo: "", model: "" }] : rows);
/** The one below takes over what the removed one took. Without one below, the one above does. */
export const removeRow = (rows: Row[], at: number) => {
  const left = rows.filter((_, i) => i !== at);
  return left.length ? left.map((row, i) => (i === left.length - 1 ? { ...row, upTo: "" } : row)) : rows;
};

/** What is wrong, by the cell: "text.0.upTo". The first one is the first on the screen. "rule" is for all of it. */
export function problemsOf(draft: Draft, models: string[] | null): Record<string, Problem> {
  const found: Record<string, Problem> = {};
  const steps = stepsOf(draft);
  for (const list of ["text", "media"] as const) {
    const rows = steps[list] ?? [];
    let last = 0;
    rows.forEach((row, i) => {
      if (i < rows.length - 1) {
        if (!row.up_to) found[`${list}.${i}.upTo`] = "noNumber";
        else if (row.up_to <= last) found[`${list}.${i}.upTo`] = "notHigher";
        last = Math.max(last, row.up_to ?? 0);
      }
      if (!row.model) found[`${list}.${i}.model`] = "noModel";
      else if (models && !models.includes(row.model)) found[`${list}.${i}.model`] = "unknownModel";
      else if (row.model === rows[i - 1]?.model) found[`${list}.${i}.model`] = "sameModel";
    });
  }
  if (!Object.keys(found).length && new Set([...steps.text, ...(steps.media ?? [])].map((step) => step.model)).size < 2) found.rule = "oneModel";
  return found;
}

export const modelPath = (model: string, tab: string) => `/admin/models/detail/${model.split("/").map(encodeURIComponent).join("/")}?tab=${tab}`;
