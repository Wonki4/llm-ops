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
  source: "default" | "team" | "exception";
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

const isLimit = (rate: Rate) => rate.rpm !== null || rate.tpm !== null;

interface KeyWithLimits {
  token: string;
  /** Limits per model LiteLLM applies to the key. Inherited ones are the team's. */
  model_rpm_limit: PerModel;
  model_tpm_limit: PerModel;
  model_rpm_inherited: boolean;
  model_tpm_inherited: boolean;
}

/** The gateway and LiteLLM both apply their limits, so the smaller one counts. */
function withLitellm(models: string[], rule: (model: string) => Rate | undefined, own: { rpm?: PerModel; tpm?: PerModel }): ({ model: string } & Rate)[] {
  return [...new Set([...models, ...Object.keys(own.rpm ?? {}), ...Object.keys(own.tpm ?? {})])]
    .sort((a, b) => a.localeCompare(b))
    .map((model) => ({ model, rpm: smaller(rule(model)?.rpm, own.rpm?.[model]), tpm: smaller(rule(model)?.tpm, own.tpm?.[model]) }))
    .filter(isLimit);
}

/** The limits of one key itself, per model. */
export function limitsOfKey(limits: AppliedRateLimit[], key: KeyWithLimits): ({ model: string } & Rate)[] {
  const ofKeys = limits.filter((x) => x.scope === "key");
  return withLitellm(
    ofKeys.map((x) => x.model),
    (model) => replaced(ofKeys, { model, scope: "key", team_id: "", user_id: "", key_hash: key.token }),
    { rpm: key.model_rpm_inherited ? null : key.model_rpm_limit, tpm: key.model_tpm_inherited ? null : key.model_tpm_limit },
  );
}

/** What is added up over the user's personal keys, per model. */
export function limitsOfUser(limits: AppliedRateLimit[]): ({ model: string } & Rate)[] {
  return byModel(limits.filter((x) => x.scope === "user" && isLimit(x))).map(([model, [{ rpm, tpm }]]) => ({ model, rpm, tpm }));
}

/** What is added up inside one team, per model: over the whole team, or over the user's own keys there. */
export function limitsInTeam(
  limits: AppliedRateLimit[],
  team: { team_id: string; model_rpm_limit?: PerModel; model_tpm_limit?: PerModel },
  scope: "team" | "team_user",
): ({ model: string } & Rate)[] {
  const rules = limits.filter((x) => x.team_id === team.team_id && x.scope === scope);
  return withLitellm(
    rules.map((x) => x.model),
    (model) => rules.find((x) => x.model === model),
    // LiteLLM has limits per model for a team, not for a person in it.
    scope === "team" ? { rpm: team.model_rpm_limit, tpm: team.model_tpm_limit } : {},
  );
}
