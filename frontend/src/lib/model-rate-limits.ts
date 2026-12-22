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
export function ownsRule(limit: AppliedRateLimit, page: RateLimitPage): boolean {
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

/** One model as one key sees it. null means the limit cannot apply: a personal key has no team. */
export interface KeyRateLimits {
  model: string;
  key: Rate;
  team_user: Rate | null;
  user: Rate;
  team: Rate | null;
}

interface KeyWithLimits {
  token: string;
  team_id: string | null;
  /** Per model limits LiteLLM applies to the key itself. */
  model_rpm_limit: Record<string, number> | null;
  model_tpm_limit: Record<string, number> | null;
}

/** Every limit a call with this key counts against, per model. ``limits`` are those of the key's owner. */
export function limitsOfKey(limits: AppliedRateLimit[], key: KeyWithLimits): KeyRateLimits[] {
  const { model_rpm_limit: rpms, model_tpm_limit: tpms, team_id, token } = key;
  const rate = (limit?: Rate): Rate => ({ rpm: limit?.rpm ?? null, tpm: limit?.tpm ?? null });
  const smaller = (a: number | null, b: number | undefined) => (a === null ? (b ?? null) : Math.min(a, b ?? a));
  const models = new Set([...limits.map((x) => x.model), ...Object.keys(rpms ?? {}), ...Object.keys(tpms ?? {})]);
  return [...models]
    .sort((a, b) => a.localeCompare(b))
    .map((model) => {
      const own = rate(replaced(limits, { model, scope: "key", team_id: "", user_id: "", key_hash: token }));
      const find = (scope: RateLimitScope, team = "") =>
        rate(limits.find((x) => x.model === model && x.scope === scope && x.team_id === team));
      return {
        model,
        key: { rpm: smaller(own.rpm, rpms?.[model]), tpm: smaller(own.tpm, tpms?.[model]) },
        team_user: team_id ? find("team_user", team_id) : null,
        user: find("user"),
        team: team_id ? find("team", team_id) : null,
      };
    });
}
