import { ALL_MODELS } from "./model-budgets";

export type RateLimitScope = "user" | "team_user" | "key" | "team";

const RATE_LIMIT_SCOPES: RateLimitScope[] = ["user", "team_user", "key", "team"];

/** Who a rule is for. All empty means everyone. */
export interface RateLimitSubject {
  team_id: string;
  user_id: string;
  key_hash: string;
}

/** A limit as it applies to one user or team, and the kind of rule it comes from. */
export interface AppliedRateLimit extends RateLimitSubject {
  rule_id: string;
  model: string;
  scope: RateLimitScope;
  team_alias: string | null;
  key_alias: string | null;
  rpm: number | null;
  tpm: number | null;
  source: "default" | "group" | "team" | "exception";
  /** Of a rule over all models: those that it leaves out. */
  without: string[];
}

/** null is unlimited, undefined is not a limit. */
export function parseLimit(text: string): number | null | undefined {
  const digits = text.replace(/[,\s]/g, "");
  if (!digits) return null;
  const value = Number(digits);
  return /^\d+$/.test(digits) && value >= 1 && value < 1e12 ? value : undefined;
}

type Target = RateLimitSubject & { model: string; scope: RateLimitScope };

/** The limit that applies to this target: the most specific one. */
export function replaced<T extends Target>(limits: T[], target: Target): T | undefined {
  const fields = ["team_id", "user_id", "key_hash"] as const;
  const named = (limit: T) => fields.filter((f) => limit[f]).length;
  return limits
    .filter((x) => x.model === target.model && x.scope === target.scope && fields.every((f) => !x[f] || x[f] === target[f]))
    .sort((a, b) => named(b) - named(a))[0];
}

export function byModel<T extends { model: string; scope: RateLimitScope }>(limits: T[]): [string, T[]][] {
  const models = new Map<string, T[]>();
  for (const limit of limits) models.set(limit.model, [...(models.get(limit.model) ?? []), limit]);
  const order = (limit: T) => RATE_LIMIT_SCOPES.indexOf(limit.scope);
  return [...models]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([model, list]) => [model, list.sort((a, b) => order(a) - order(b))]);
}

export type Rate = Pick<AppliedRateLimit, "rpm" | "tpm">;

type PerModel = Record<string, number> | null | undefined;

const smaller = (...values: (number | null | undefined)[]) => {
  const set = values.filter((v) => v !== null && v !== undefined);
  return set.length ? Math.min(...set) : null;
};

/** TPM and RPM, as far as one of the rates has them. What is not limited is not shown. */
export function kindsSet(rates: Rate[]): (keyof Rate)[] {
  return (["tpm", "rpm"] as const).filter((kind) => rates.some((x) => x[kind] !== null));
}

/** "TPM 50,000 · RPM 200", without what is not limited. */
export const rateText = (rate: Rate) => kindsSet([rate]).map((kind) => `${kind.toUpperCase()} ${rate[kind]?.toLocaleString()}`).join(" · ");

const isLimit = (rate: Rate) => rate.rpm !== null || rate.tpm !== null;

const ofModels = <T extends { model: string }>(rules: T[]) => rules.filter((x) => x.model !== ALL_MODELS);

/** The rules that apply to one key, to the user's personal keys together, and in one team. One per model. */
export function rulesOfKey(limits: AppliedRateLimit[], token: string): AppliedRateLimit[] {
  const ofKeys = limits.filter((x) => x.scope === "key");
  return [...new Set(ofKeys.map((x) => x.model))].flatMap((model) => replaced(ofKeys, { model, scope: "key", team_id: "", user_id: "", key_hash: token }) ?? []);
}
export const rulesOfUser = (limits: AppliedRateLimit[]) => limits.filter((x) => x.scope === "user");
export const rulesInTeam = (limits: AppliedRateLimit[], teamId: string, scope: "team" | "team_user") => limits.filter((x) => x.scope === scope && x.team_id === teamId);

/** TPM and RPM over all models together, of the rules of one subject and of LiteLLM. Both hold theirs, so the smaller one counts. */
export function totalRate(rules: AppliedRateLimit[], litellm: Rate): Rate {
  const total = rules.find((x) => x.model === ALL_MODELS);
  return { rpm: smaller(total?.rpm, litellm.rpm), tpm: smaller(total?.tpm, litellm.tpm) };
}

interface KeyWithLimits {
  token: string;
  /** Limits per model LiteLLM applies to the key. Inherited ones are the team's. */
  model_rpm_limit: PerModel;
  model_tpm_limit: PerModel;
  model_rpm_inherited: boolean;
  model_tpm_inherited: boolean;
}

/** The gateway and LiteLLM both apply their limits, so the smaller one counts. */
function withLitellm(rules: AppliedRateLimit[], own: { rpm?: PerModel; tpm?: PerModel }): ({ model: string } & Rate)[] {
  const rule = new Map(ofModels(rules).map((x) => [x.model, x]));
  return [...new Set([...rule.keys(), ...Object.keys(own.rpm ?? {}), ...Object.keys(own.tpm ?? {})])]
    .sort((a, b) => a.localeCompare(b))
    .map((model) => ({ model, rpm: smaller(rule.get(model)?.rpm, own.rpm?.[model]), tpm: smaller(rule.get(model)?.tpm, own.tpm?.[model]) }))
    .filter(isLimit);
}

/** The limits of one key itself, per model. */
export function limitsOfKey(limits: AppliedRateLimit[], key: KeyWithLimits): ({ model: string } & Rate)[] {
  return withLitellm(rulesOfKey(limits, key.token), {
    rpm: key.model_rpm_inherited ? null : key.model_rpm_limit,
    tpm: key.model_tpm_inherited ? null : key.model_tpm_limit,
  });
}

/** What is added up over the user's personal keys, per model. */
export function limitsOfUser(limits: AppliedRateLimit[]): ({ model: string } & Rate)[] {
  return byModel(ofModels(rulesOfUser(limits)).filter(isLimit)).map(([model, [{ rpm, tpm }]]) => ({ model, rpm, tpm }));
}

/** The limits per model that count besides the total, then what the total leaves out, also without a limit. */
export function apart(models: ({ model: string } & Rate)[], without: string[]): [typeof models, typeof models] {
  const limits = new Map(models.map((x) => [x.model, x]));
  return [models.filter((x) => !without.includes(x.model)), without.map((model) => limits.get(model) ?? { model, tpm: null, rpm: null })];
}

/** What is added up inside one team, per model: over the whole team, or over the user's own keys there. */
export function limitsInTeam(
  limits: AppliedRateLimit[],
  team: { team_id: string; model_rpm_limit?: PerModel; model_tpm_limit?: PerModel },
  scope: "team" | "team_user",
): ({ model: string } & Rate)[] {
  // LiteLLM has limits per model for a team, not for a person in it.
  return withLitellm(rulesInTeam(limits, team.team_id, scope), scope === "team" ? { rpm: team.model_rpm_limit, tpm: team.model_tpm_limit } : {});
}
