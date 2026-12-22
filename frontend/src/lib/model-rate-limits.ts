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

interface KeyWithLimits {
  token: string;
  team_id: string | null;
  /** Limits LiteLLM applies to the key itself, over all models and per model. */
  rpm_limit: number | null;
  tpm_limit: number | null;
  model_rpm_limit: Record<string, number> | null;
  model_tpm_limit: Record<string, number> | null;
}

/**
 * How much of each limited model one key can use in a minute: the smallest limit a call with it counts
 * against. ``limits`` and ``account``, the limit over all models together, are those of the key's owner.
 * Models without a limit of their own are left out.
 */
export function limitsOfKey(
  limits: AppliedRateLimit[],
  key: KeyWithLimits,
  account?: { rpm_limit?: number | null; tpm_limit?: number | null },
): ({ model: string } & Rate)[] {
  const { token, team_id } = key;
  const models = new Set([
    ...limits.map((x) => x.model),
    ...Object.keys(key.model_rpm_limit ?? {}),
    ...Object.keys(key.model_tpm_limit ?? {}),
  ]);
  return [...models]
    .sort((a, b) => a.localeCompare(b))
    .flatMap((model) => {
      const own = replaced(limits, { model, scope: "key", team_id: "", user_id: "", key_hash: token });
      const added = limits.filter(
        (x) => x.model === model && (x.scope === "user" || (x.scope !== "key" && !!team_id && x.team_id === team_id)),
      );
      const smallest = (...values: (number | null | undefined)[]) => {
        const set = values.filter((v) => v !== null && v !== undefined);
        return set.length ? Math.min(...set) : null;
      };
      const rpm = smallest(own?.rpm, key.model_rpm_limit?.[model], ...added.map((x) => x.rpm));
      const tpm = smallest(own?.tpm, key.model_tpm_limit?.[model], ...added.map((x) => x.tpm));
      if (rpm === null && tpm === null) return [];
      return [{ model, rpm: smallest(rpm, key.rpm_limit, account?.rpm_limit), tpm: smallest(tpm, key.tpm_limit, account?.tpm_limit) }];
    });
}

/** What is added up over all keys of the user, per model. */
export function limitsOfUser(limits: AppliedRateLimit[]): ({ model: string } & Rate)[] {
  return byModel(limits.filter((x) => x.scope === "user" && (x.rpm !== null || x.tpm !== null))).map(([model, [{ rpm, tpm }]]) => ({ model, rpm, tpm }));
}

/** What is added up inside one team, per model: over the user's own keys there, and over the whole team. */
export function limitsInTeam(limits: AppliedRateLimit[], teamId: string): { model: string; team_user: Rate; team: Rate }[] {
  return byModel(limits.filter((x) => x.team_id === teamId)).flatMap(([model, list]) => {
    const rate = (scope: RateLimitScope): Rate => {
      const found = list.find((x) => x.scope === scope);
      return { rpm: found?.rpm ?? null, tpm: found?.tpm ?? null };
    };
    const row = { model, team_user: rate("team_user"), team: rate("team") };
    return [row.team_user, row.team].some((x) => x.rpm !== null || x.tpm !== null) ? [row] : [];
  });
}
