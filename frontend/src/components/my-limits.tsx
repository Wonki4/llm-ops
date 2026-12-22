"use client";

// The signed-in user's own limits and budgets.
// Each screen shows what is set for its own subject: a key, the user, or a team and the user in it.

import { Fragment, useMemo, useState } from "react";
import { useTranslations } from "next-intl";

import { Spent, useStartsAgain, type Texts as BudgetTexts } from "@/components/model-budgets";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useMe, useModels, useMyTeams } from "@/hooks/use-api";
import { useMyBudgets } from "@/hooks/use-model-budgets";
import { useMyRateLimits } from "@/hooks/use-model-rate-limits";
import { buildAccessGroupIndex, mayCall } from "@/lib/access-groups";
import { ALL_MODELS, budgetsInTeam, hasBudget, money, type BudgetRow, type BudgetSubject } from "@/lib/model-budgets";
import { limitsInTeam, limitsOfKey, limitsOfUser, type Rate } from "@/lib/model-rate-limits";
import type { ApiKey, Team, TeamMembership } from "@/types";

type Texts = ReturnType<typeof useTranslations<"modelRateLimits">>;

const totalOf = (x?: { rpm_limit?: number | null; tpm_limit?: number | null }): Rate => ({ rpm: x?.rpm_limit ?? null, tpm: x?.tpm_limit ?? null });
const NO_RATE: Rate = { rpm: null, tpm: null };

function Limit({ value, t }: { value: number | null; t: Texts }) {
  return value?.toLocaleString() ?? <span className="font-normal text-muted-foreground">{t("noLimit")}</span>;
}

function Budget({ value, t }: { value: number | null; t: Texts }) {
  return value === null ? <Limit value={null} t={t} /> : money(value);
}

/** "$12.00 / $20.00". Without a row nothing is known to be spent, and nothing is limited. */
function SpentOfBudget({ row, t, tb }: { row?: BudgetRow; t: Texts; tb: BudgetTexts }) {
  if (!row) return <Budget value={null} t={t} />;
  return (
    <span>
      <Spent row={row} t={tb} /> <span className="font-normal text-muted-foreground">/</span> <Budget value={row.budget} t={t} />
    </span>
  );
}

// ─── Keys ─────────────────────────────────────────────────────

interface KeyLimits {
  /** The key's own limit over all models together. */
  total: Rate | null;
  models: ({ model: string } & Rate)[];
  /** The key's budgets, if it has any. */
  budgets?: BudgetSubject;
}

/** What is set for a key itself, on the models it can call. */
export function useKeyLimits(): (key: ApiKey) => KeyLimits | null {
  const limits = useMyRateLimits().data;
  const budgets = useMyBudgets().data;
  const models = useModels().data;
  const teams = useMyTeams().data;
  const me = useMe().data;
  const index = useMemo(() => buildAccessGroupIndex(models), [models]);
  const byName = useMemo(() => new Map(models?.map((m) => [m.model_name, m])), [models]);
  return (key) => {
    const owner = key.team_id ? teams?.find((x) => x.team_id === key.team_id) : me?.models && { models: me.models };
    const callable = ({ model }: { model: string }) => model === ALL_MODELS || mayCall(model, key.models, owner, index, byName);
    const ofModels = limitsOfKey(limits ?? [], key).filter(callable);
    const total = key.rpm_limit != null || key.tpm_limit != null ? totalOf(key) : null;
    const found = budgets?.subjects.find((x) => x.scope === "key" && x.key_hash === key.token);
    const own = found && { ...found, models: found.models.filter((x) => x.budget !== null && callable(x)) };
    if (!total && ofModels.length === 0 && !hasBudget(own)) return null;
    return { total, models: ofModels, budgets: hasBudget(own) ? own : undefined };
  };
}

const FEW = 5;

/** The row under a key: its limits and budgets, over all models together and per model. */
export function KeyLimitsRow({ limits, colSpan }: { limits: KeyLimits | null; colSpan: number }) {
  const t = useTranslations("modelRateLimits");
  const tb = useTranslations("modelBudgets");
  const [all, setAll] = useState(false);
  if (!limits) return null;
  const { total, budgets } = limits;
  const hasRates = total !== null || limits.models.length > 0;
  const rate = new Map(limits.models.map((x) => [x.model, x]));
  const budget = new Map(budgets?.models.map((x) => [x.model, x]));
  const models = [...new Set([...rate.keys(), ...budget.keys()])].filter((x) => x !== ALL_MODELS).sort((a, b) => a.localeCompare(b));
  const cells = (rates: Rate, row?: BudgetRow) => (
    <>
      {hasRates &&
        (["tpm", "rpm"] as const).map((kind) => (
          <span key={kind} className="flex justify-between gap-2 tabular-nums">
            <span className="font-normal text-muted-foreground">{kind.toUpperCase()}</span>
            <Limit value={rates[kind]} t={t} />
          </span>
        ))}
      {budgets && (
        <span className="flex justify-between gap-2 tabular-nums max-sm:col-start-2 max-sm:col-end-[-1]">
          <span className="font-normal text-muted-foreground">{tb("budget")}</span>
          <SpentOfBudget row={row} t={t} tb={tb} />
        </span>
      )}
    </>
  );
  // On a phone the budget goes below TPM and RPM.
  const columns = !hasRates ? "grid-cols-[auto_auto]" : budgets ? "grid-cols-[auto_auto_auto] sm:grid-cols-[auto_auto_auto_auto]" : "grid-cols-[auto_auto_auto]";
  return (
    <TableRow data-testid="key-model-limits" className="hover:bg-transparent">
      <TableCell colSpan={colSpan} className="pt-0 pb-3">
        <div className={`inline-grid ${columns} gap-x-6 gap-y-1 rounded-md bg-muted/50 px-3 py-2 text-xs`}>
          {(total || budget.has(ALL_MODELS)) && (
            <div className="col-span-full grid grid-cols-subgrid gap-y-1 font-bold not-last:mb-1 not-last:border-b not-last:pb-1.5">
              <span>{t("allModels")}</span>
              {cells(total ?? NO_RATE, budget.get(ALL_MODELS))}
            </div>
          )}
          {(all ? models : models.slice(0, FEW)).map((model) => (
            <Fragment key={model}>
              <span className="font-mono">{model}</span>
              {cells(rate.get(model) ?? NO_RATE, budget.get(model))}
            </Fragment>
          ))}
          {models.length > FEW && (
            <button type="button" className="col-span-full text-left text-primary hover:underline" onClick={() => setAll(!all)}>
              {all ? t("fewerModels") : t("moreModels", { count: models.length - FEW })}
            </button>
          )}
        </div>
      </TableCell>
    </TableRow>
  );
}

/** What the numbers under the keys of a page mean. */
export function KeyLimitsHint({ limits }: { limits: (KeyLimits | null)[] }) {
  const t = useTranslations("keys");
  const tb = useTranslations("modelBudgets");
  const starts = useMyBudgets().data?.starts_again;
  if (!limits.some(Boolean)) return null;
  return (
    <p className="text-xs text-muted-foreground">
      {t("modelLimitsHint")} {starts && limits.some((x) => x?.budgets) && <BudgetHint text={tb("keyHint")} starts={starts} />}
    </p>
  );
}

function BudgetHint({ text, starts }: { text: string; starts: string }) {
  const t = useTranslations("modelBudgets");
  const startsAgain = useStartsAgain();
  return (
    <>
      {text} {t("startsAgain", { date: startsAgain(starts) })} {t("late")}
    </>
  );
}

// ─── The user, and a team ─────────────────────────────────────

/** Numbers over all models together, if there are any, then per model. */
function LimitsCard<T>({
  title,
  hint,
  columns,
  total,
  models,
  cells,
  testId = "rate-limits",
}: {
  title: string;
  hint: React.ReactNode;
  columns: string[];
  total?: T;
  models: (T & { model: string })[];
  cells: (row: T) => React.ReactNode;
  testId?: string;
}) {
  const t = useTranslations("modelRateLimits");
  if (!total && models.length === 0) return null;
  return (
    <Card data-testid={testId}>
      <CardHeader>
        <CardTitle className="text-base">{title}</CardTitle>
        <p className="text-sm text-muted-foreground">{hint}</p>
      </CardHeader>
      <CardContent>
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                {[t("model"), ...columns].map((name) => (
                  <TableHead key={name} className="break-keep whitespace-normal">
                    {name}
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody className="tabular-nums [&_td]:align-top">
              {total && (
                <TableRow className="font-bold">
                  <TableCell>{t("allModels")}</TableCell>
                  {cells(total)}
                </TableRow>
              )}
              {models.map((x) => (
                <TableRow key={x.model}>
                  <TableCell className="font-mono text-xs leading-5">{x.model}</TableCell>
                  {cells(x)}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      </CardContent>
    </Card>
  );
}

function RateCell({ rate, t }: { rate: Rate; t: Texts }) {
  return (
    <TableCell>
      {rate.tpm === null && rate.rpm === null && <Limit value={null} t={t} />}
      {rate.tpm !== null && <div>TPM {rate.tpm.toLocaleString()}</div>}
      {rate.rpm !== null && <div>RPM {rate.rpm.toLocaleString()}</div>}
    </TableCell>
  );
}

/** The limits of one team and of the signed-in user in it. */
export function TeamRateLimits({ team, member }: { team: Team; member: TeamMembership }) {
  const t = useTranslations("modelRateLimits");
  return (
    <LimitsCard
      title={t("teamTitle")}
      hint={t("teamHint")}
      columns={[t("col_team"), t("col_team_user")]}
      total={{ team: totalOf(team), team_user: totalOf(member) }}
      models={limitsInTeam(useMyRateLimits().data ?? [], team)}
      cells={(x) => (
        <>
          <RateCell rate={x.team} t={t} />
          <RateCell rate={x.team_user} t={t} />
        </>
      )}
    />
  );
}

/** The limits of the signed-in user's personal keys. LiteLLM's TPM and RPM of the user also count team keys, so they are not in here. */
export function MyRateLimits() {
  const t = useTranslations("modelRateLimits");
  return (
    <LimitsCard<Rate>
      title={t("mineTitle")}
      hint={t("mineHint")}
      columns={["TPM", "RPM"]}
      models={limitsOfUser(useMyRateLimits().data ?? [])}
      cells={(x) => (
        <>
          <TableCell>
            <Limit value={x.tpm} t={t} />
          </TableCell>
          <TableCell>
            <Limit value={x.rpm} t={t} />
          </TableCell>
        </>
      )}
    />
  );
}

/** What the signed-in user's personal keys spent this month, beside the budgets for them. */
export function MyBudgets() {
  const t = useTranslations("modelBudgets");
  const shared = useTranslations("modelRateLimits");
  const query = useMyBudgets();
  if (query.isError)
    return (
      <p role="alert" className="text-sm text-destructive">
        {t("loadError")} {query.error.message}
      </p>
    );
  const mine = query.data?.subjects.find((x) => x.scope === "user");
  if (!query.data || !mine || !hasBudget(mine)) return null;
  return (
    <LimitsCard
      testId="my-budgets"
      title={t("title")}
      hint={<BudgetHint text={t("mineHint")} starts={query.data.starts_again} />}
      columns={[t("spent"), t("budget")]}
      total={mine.models.find((x) => x.model === ALL_MODELS)}
      models={mine.models.filter((x) => x.model !== ALL_MODELS)}
      cells={(x) => (
        <>
          <TableCell>
            <Spent row={x} t={t} />
          </TableCell>
          <TableCell>
            <Budget value={x.budget} t={shared} />
          </TableCell>
        </>
      )}
    />
  );
}

/** What a team, and the signed-in user in it, spent this month beside the budgets. Others may open a team's page too, but get no budgets and see none. */
export function TeamBudgets({ teamId }: { teamId: string }) {
  const t = useTranslations("modelBudgets");
  const shared = useTranslations("modelRateLimits");
  const data = useMyBudgets(teamId).data;
  if (!data) return null;
  const rows = budgetsInTeam(data.subjects);
  return (
    <LimitsCard
      testId="team-budgets"
      title={t("title")}
      hint={<BudgetHint text={t("teamHint")} starts={data.starts_again} />}
      columns={[shared("col_team"), shared("col_team_user")]}
      total={rows.find((x) => x.model === ALL_MODELS)}
      models={rows.filter((x) => x.model !== ALL_MODELS)}
      cells={(x) => (
        <>
          <TableCell className="break-keep whitespace-normal">
            <SpentOfBudget row={x.team} t={shared} tb={t} />
          </TableCell>
          <TableCell className="break-keep whitespace-normal">
            <SpentOfBudget row={x.team_user} t={shared} tb={t} />
          </TableCell>
        </>
      )}
    />
  );
}
