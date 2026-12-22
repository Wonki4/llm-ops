export type RateLimitScope = "user" | "team_user" | "key" | "team";

export const RATE_LIMIT_SCOPES: RateLimitScope[] = ["user", "team_user", "key", "team"];

/** Who a rule is for. All empty means everyone. */
export interface RateLimitSubject {
  team_id: string;
  user_id: string;
  key_hash: string;
}

export interface RateLimitRule extends RateLimitSubject {
  id: string;
  model: string;
  scope: RateLimitScope;
  team_alias: string | null;
  key_alias: string | null;
  key_owner: string | null;
  rpm: number | null;
  tpm: number | null;
  updated_by: string | null;
  updated_at: string | null;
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

/** The page the limits are shown on: a user's or a team's. */
export type RateLimitPage = { userId: string; teamId?: undefined } | { teamId: string; userId?: undefined };

/** null is unlimited, undefined is not a limit. */
export function parseLimit(text: string): number | null | undefined {
  const digits = text.replace(/[,\s]/g, "");
  if (!digits) return null;
  const value = Number(digits);
  return /^\d+$/.test(digits) && value >= 1 && value <= 1e12 ? value : undefined;
}

/** Whom a change made on this page is for, or null when it belongs on another page. */
export function changeableSubject(
  limit: Pick<AppliedRateLimit, "scope" | keyof RateLimitSubject>,
  page: RateLimitPage,
): RateLimitSubject | null {
  const everyone = { team_id: "", user_id: "", key_hash: "" };
  if (page.teamId !== undefined) {
    if (limit.scope === "team") return { ...everyone, team_id: page.teamId };
    return limit.scope === "team_user" ? { ...everyone, team_id: page.teamId, user_id: limit.user_id } : null;
  }
  if (limit.scope === "user") return { ...everyone, user_id: page.userId };
  if (limit.scope === "team_user") return { ...everyone, team_id: limit.team_id, user_id: page.userId };
  return limit.scope === "key" && limit.key_hash ? { ...everyone, key_hash: limit.key_hash } : null;
}

/** Whether the rule behind a limit is this page's own, so removing it here affects no one else. */
export function ownsRule(limit: Pick<AppliedRateLimit, "scope" | "source" | keyof RateLimitSubject>, page: RateLimitPage): boolean {
  if (!changeableSubject(limit, page) || limit.source === "default") return false;
  return limit.source === "exception" || page.teamId !== undefined;
}

type Target = RateLimitSubject & { model: string; scope: RateLimitScope };

/** The limit that applies to this target until it gets an exception: the most specific one. */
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

export type Rate = Pick<RateLimitRule, "rpm" | "tpm">;

type PerModel = Record<string, number> | null | undefined;

const smaller = (...values: (number | null | undefined)[]) => {
  const set = values.filter((v) => v !== null && v !== undefined);
  return set.length ? Math.min(...set) : null;
};

const isLimit = (rate: Rate) => rate.rpm !== null || rate.tpm !== null;

interface KeyWithLimits {
  token: string;
  /** Limits per model LiteLLM applies to the key. Inherited ones are the team's. */
  model_rpm_limit: PerModel;
  model_tpm_limit: PerModel;
  model_rpm_inherited: boolean;
  model_tpm_inherited: boolean;
}

/** The limits of one key itself, per model. The gateway and LiteLLM both apply theirs, so the smaller one counts. */
export function limitsOfKey(limits: AppliedRateLimit[], key: KeyWithLimits): ({ model: string } & Rate)[] {
  const ofKeys = limits.filter((x) => x.scope === "key");
  const own = { rpm: key.model_rpm_inherited ? null : key.model_rpm_limit, tpm: key.model_tpm_inherited ? null : key.model_tpm_limit };
  const models = new Set([...ofKeys.map((x) => x.model), ...Object.keys(own.rpm ?? {}), ...Object.keys(own.tpm ?? {})]);
  return [...models]
    .sort((a, b) => a.localeCompare(b))
    .map((model) => {
      const rule = replaced(ofKeys, { model, scope: "key", team_id: "", user_id: "", key_hash: key.token });
      return { model, rpm: smaller(rule?.rpm, own.rpm?.[model]), tpm: smaller(rule?.tpm, own.tpm?.[model]) };
    })
    .filter(isLimit);
}

/** What is added up over the user's personal keys, per model. */
export function limitsOfUser(limits: AppliedRateLimit[]): ({ model: string } & Rate)[] {
  return byModel(limits.filter((x) => x.scope === "user" && isLimit(x))).map(([model, [{ rpm, tpm }]]) => ({ model, rpm, tpm }));
}

/** What is added up inside one team, per model: over the whole team, and over the user's own keys there. */
export function limitsInTeam(
  limits: AppliedRateLimit[],
  team: { team_id: string; model_rpm_limit?: PerModel; model_tpm_limit?: PerModel },
): { model: string; team: Rate; team_user: Rate }[] {
  const here = limits.filter((x) => x.team_id === team.team_id);
  const models = new Set([...here.map((x) => x.model), ...Object.keys(team.model_rpm_limit ?? {}), ...Object.keys(team.model_tpm_limit ?? {})]);
  return [...models]
    .sort((a, b) => a.localeCompare(b))
    .map((model) => {
      const rule = (scope: RateLimitScope) => here.find((x) => x.model === model && x.scope === scope);
      const [whole, mine] = [rule("team"), rule("team_user")];
      return {
        model,
        team: { rpm: smaller(whole?.rpm, team.model_rpm_limit?.[model]), tpm: smaller(whole?.tpm, team.model_tpm_limit?.[model]) },
        team_user: { rpm: mine?.rpm ?? null, tpm: mine?.tpm ?? null },
      };
    })
    .filter((x) => isLimit(x.team) || isLimit(x.team_user));
}
