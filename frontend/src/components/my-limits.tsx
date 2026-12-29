"use client";

// The signed-in user's own limits and budgets.
// Each screen shows what is set for its own subject: a key, the user, or a team and the user in it.

import { Fragment, useMemo, useState } from "react";
import { useTranslations } from "next-intl";

import { usePeriodText } from "@/components/budget-period";
import { AskForBudget } from "@/components/personal-budget-request";
import { OutsideLine } from "@/components/subject-limits";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useMe, useModels, useMyTeams } from "@/hooks/use-api";
import { useMyBudgets } from "@/hooks/use-model-budgets";
import { useMyRateLimits } from "@/hooks/use-model-rate-limits";
import { buildAccessGroupIndex, mayCall } from "@/lib/access-groups";
import { draftOf } from "@/lib/budget-periods";
import { ALL_MODELS, budgetRows, hasBudget, isUsedUp, money, oldBudget, type BudgetRow, type BudgetSubject } from "@/lib/model-budgets";
import { apart, kindsSet, limitsInTeam, limitsOfKey, limitsOfUser, rulesInTeam, rulesOfKey, rulesOfUser, totalRate, type Rate } from "@/lib/model-rate-limits";
import { cn } from "@/lib/utils";
import type { ApiKey, Team } from "@/types";

type BudgetTexts = ReturnType<typeof useTranslations<"modelBudgets">>;

const totalOf = (x?: { rpm_limit?: number | null; tpm_limit?: number | null }): Rate => ({ rpm: x?.rpm_limit ?? null, tpm: x?.tpm_limit ?? null });
const NO_RATE: Rate = { rpm: null, tpm: null };

/** TPM and RPM over all models of the user. LiteLLM counts team keys into its own, the gateway only personal keys. */
export function useMyTotalRate(): { rate: Rate; withTeamKeys: boolean; without: string[] } {
  const litellm = totalOf(useMe().data);
  const rules = rulesOfUser(useMyRateLimits().data ?? []);
  const rate = totalRate(rules, litellm);
  const withTeamKeys = kindsSet([rate]).some((kind) => rate[kind] === litellm[kind]);
  // LiteLLM leaves out no model.
  return { rate, withTeamKeys, without: withTeamKeys ? [] : (rules.find((x) => x.model === ALL_MODELS)?.without ?? []) };
}

/** Whether the user's personal keys can call a model. Not before the models are known. */
function useMayCall(): (model: string) => boolean {
  const models = useModels().data;
  const me = useMe().data;
  const index = useMemo(() => buildAccessGroupIndex(models), [models]);
  const byName = useMemo(() => new Map(models?.map((m) => [m.model_name, m])), [models]);
  return (model) => !!models && !!me && mayCall(model, [], me.models && { models: me.models }, index, byName);
}

/** Beside rows that have a value. Where no row has one, there is no column. */
const NOTHING = <span className="font-normal text-muted-foreground">-</span>;

function Spent({ row, t }: { row: BudgetRow; t: BudgetTexts }) {
  const text = usePeriodText();
  if (row.spent === null) return <span className="text-muted-foreground">-</span>;
  if (!isUsedUp(row)) return text.spent(row.spent, row.window);
  return (
    <span className="text-destructive">
      {text.spent(row.spent, row.window)} <span className="text-xs whitespace-nowrap">{t("usedUp")}</span>
    </span>
  );
}

/** "Today $12.00 / $20.00". */
function SpentOfBudget({ row, budget, tb }: { row: BudgetRow; budget: number; tb: BudgetTexts }) {
  const text = usePeriodText();
  return (
    <span>
      <Spent row={row} t={tb} /> <span className="font-normal text-muted-foreground">/</span> {money(budget)}
      {/* "Since December 20" alone would not say how long. */}
      {draftOf(row.period).choice === "custom" && <span className="font-normal text-muted-foreground"> · {text.period(row.period)}</span>}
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
    const rate = totalRate(rulesOfKey(limits ?? [], key.token), totalOf(key));
    const total = kindsSet([rate]).length ? rate : null;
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
  const kinds = kindsSet([total ?? NO_RATE, ...limits.models]);
  const rate = new Map(limits.models.map((x) => [x.model, x]));
  const budget = new Map(budgets?.models.map((x) => [x.model, x]));
  const models = [...new Set([...rate.keys(), ...budget.keys()])].filter((x) => x !== ALL_MODELS).sort((a, b) => a.localeCompare(b));
  const cells = (rates: Rate, row?: BudgetRow) => (
    <>
      {kinds.map((kind) => (
        // Without a value the place stays empty, so that the others stay in their column.
        <span key={kind} className="flex justify-between gap-2 tabular-nums">
          {rates[kind] !== null && (
            <>
              <span className="font-normal text-muted-foreground">{kind.toUpperCase()}</span>
              {rates[kind].toLocaleString()}
            </>
          )}
        </span>
      ))}
      {budgets && (
        <span className={cn("flex justify-between gap-2 tabular-nums", kinds.length > 0 && "max-sm:col-start-2 max-sm:col-end-[-1]", (!row || row.budget === null) && "max-sm:hidden")}>
          {row && row.budget !== null && (
            <>
              <span className="font-normal text-muted-foreground">{tb("budget")}</span>
              <SpentOfBudget row={row} budget={row.budget} tb={tb} />
            </>
          )}
        </span>
      )}
    </>
  );
  // On a phone the budget goes below TPM and RPM.
  const columns = [
    "grid-cols-[auto_auto]",
    budgets ? "grid-cols-[auto_auto] sm:grid-cols-[auto_auto_auto]" : "grid-cols-[auto_auto]",
    budgets ? "grid-cols-[auto_auto_auto] sm:grid-cols-[auto_auto_auto_auto]" : "grid-cols-[auto_auto_auto]",
  ][kinds.length];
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
  if (!limits.some(Boolean)) return null;
  return (
    <p className="text-xs break-keep text-muted-foreground">
      {t("modelLimitsHint")}
      {limits.some((x) => x?.budgets) && ` ${tb("keyHint")} ${tb("late")}`}
    </p>
  );
}

// ─── The user, and a team ─────────────────────────────────────

function SubjectCard({ title, hint, testId, children }: { title: string; hint?: React.ReactNode; testId: string; children: React.ReactNode }) {
  return (
    <Card data-testid={testId}>
      <CardHeader>
        <CardTitle className="text-base">{title}</CardTitle>
        {hint && <p className="text-sm break-keep text-muted-foreground">{hint}</p>}
      </CardHeader>
      <CardContent className="space-y-6">{children}</CardContent>
    </Card>
  );
}

function Part({ title, hint, children }: { title: string; hint?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="space-y-2">
      <h3 className="text-sm font-semibold">{title}</h3>
      {hint && <p className="text-sm break-keep text-muted-foreground">{hint}</p>}
      {children}
    </section>
  );
}

function NumbersTable({ columns, children }: { columns: string[]; children: React.ReactNode }) {
  return (
    <div className="rounded-lg border">
      <Table>
        <TableHeader>
          <TableRow>
            {columns.map((name) => (
              <TableHead key={name} className="break-keep whitespace-normal">
                {name}
              </TableHead>
            ))}
          </TableRow>
        </TableHeader>
        <TableBody className="tabular-nums [&_td]:align-top">{children}</TableBody>
      </Table>
    </div>
  );
}

/** What was spent beside the budgets: over all models together, if there is such a row, then per model that has one.
 *  Below that what the total leaves out, also without a budget. */
function BudgetTable({ rows, mayCall = () => true }: { rows: BudgetRow[]; mayCall?: (model: string) => boolean }) {
  const t = useTranslations("modelBudgets");
  const shared = useTranslations("modelRateLimits");
  const tp = useTranslations("budgetPeriods");
  const person = useTranslations("peopleLimits");
  const text = usePeriodText();
  const [inTotal, outside] = budgetRows(rows, mayCall);
  const columns = [shared("model"), t("spent"), t("budget")];
  const show = (x: BudgetRow, nothing: React.ReactNode) => (
    <TableRow key={x.model} className={x.model === ALL_MODELS ? "font-bold" : undefined}>
      {x.model === ALL_MODELS ? <TableCell className="break-keep whitespace-normal">{t("allModels")}</TableCell> : <ModelCell name={x.model} />}
      <TableCell className="break-keep whitespace-normal">
        <Spent row={x} t={t} />
      </TableCell>
      <TableCell className="break-keep whitespace-normal">
        {x.budget === null ? nothing : text.budget(x.budget, x.period)}
        {x.period && <div className="text-xs font-normal text-muted-foreground">{x.raised_until ? person("onceUntil", { when: text.again(x.window) }) : tp("againAt", { when: text.again(x.window) })}</div>}
      </TableCell>
    </TableRow>
  );
  return (
    <NumbersTable columns={columns}>
      {inTotal.map((x) => show(x, NOTHING))}
      {outside.length > 0 && <OutsideLine columns={columns.length} />}
      {outside.map((x) => show(x, <NoLimit />))}
    </NumbersTable>
  );
}

/** Said only of what the total leaves out: nothing else in the table says that it has no limit. */
function NoLimit() {
  return <span className="text-muted-foreground">{useTranslations("subjectLimits")("noLimit")}</span>;
}

function ModelCell({ name }: { name: string }) {
  return <TableCell className="font-mono text-xs leading-5">{name}</TableCell>;
}

/** TPM and RPM over all models together, then per model. What is not limited is left out, unless the total leaves it out. */
function RateParts({ total, totalHint, without = [], models, modelsHint }: { total: Rate; totalHint?: string; without?: string[]; models: ({ model: string } & Rate)[]; modelsHint?: string }) {
  const t = useTranslations("modelRateLimits");
  const ofTotal = kindsSet([total]);
  const [beside, outside] = apart(models, ofTotal.length ? without : []);
  const ofModels = kindsSet(outside.length ? [...models, total] : models);
  const columns = [t("model"), ...ofModels.map((x) => x.toUpperCase())];
  const show = (x: { model: string } & Rate, nothing: React.ReactNode) => (
    <TableRow key={x.model}>
      <ModelCell name={x.model} />
      {ofModels.map((kind) => (
        <TableCell key={kind}>{x[kind]?.toLocaleString() ?? nothing}</TableCell>
      ))}
    </TableRow>
  );
  return (
    <>
      {ofTotal.length > 0 && (
        <Part title={t("rates")} hint={totalHint}>
          <NumbersTable columns={ofTotal.map((x) => x.toUpperCase())}>
            <TableRow>
              {ofTotal.map((kind) => (
                <TableCell key={kind}>{total[kind]?.toLocaleString()}</TableCell>
              ))}
            </TableRow>
          </NumbersTable>
        </Part>
      )}
      {ofModels.length > 0 && (
        <Part title={t("ratesPerModel")} hint={modelsHint}>
          <NumbersTable columns={columns}>
            {beside.map((x) => show(x, NOTHING))}
            {outside.length > 0 && <OutsideLine columns={columns.length} />}
            {outside.map((x) => show(x, <NoLimit />))}
          </NumbersTable>
        </Part>
      )}
    </>
  );
}

/** The budget and the limits of a team, or of the signed-in user in it.
 *  People outside a team may open its page too, but get no budgets of the gateway and see LiteLLM's alone. */
export function TeamLimits({
  team,
  scope,
  litellm,
  litellmBudget,
  budgetRequest,
}: {
  team: Team;
  scope: "team" | "team_user";
  /** What LiteLLM applies to the same team or user. */
  litellm: { max_budget: number | null; spend: number; budget_duration: string | null; tpm_limit?: number | null; rpm_limit?: number | null };
  litellmBudget: React.ReactNode;
  /** Below the budget that is shown first. */
  budgetRequest?: React.ReactNode;
}) {
  const t = useTranslations("modelRateLimits");
  const tb = useTranslations("modelBudgets");
  const query = useMyBudgets(team.team_id);
  const data = query.data;
  const subject = data?.subjects.find((x) => x.scope === scope);
  // Until the new budgets are known, LiteLLM's would look like the only one.
  const old = query.isPending && !query.failureCount ? "hidden" : oldBudget(litellm, subject);
  const limits = useMyRateLimits().data ?? [];
  const total = totalRate(rulesInTeam(limits, team.team_id, scope), totalOf(litellm));
  const models = limitsInTeam(limits, team, scope);
  const hasRates = kindsSet([total, ...models]).length > 0;
  return (
    <SubjectCard testId={`limits-${scope}`} title={t(`title_${scope}`)} hint={`${t(`hint_${scope}`)}${hasRates ? ` ${t("perMinute")}` : ""}`}>
      {data && subject && old !== "only" && (
        <Part title={tb("title")} hint={tb("late")}>
          <BudgetTable rows={subject.models} />
          {budgetRequest}
        </Part>
      )}
      {old !== "hidden" && (
        <Part title={old === "beside" ? tb("old") : tb("title")} hint={old === "beside" && tb("oldHint")}>
          {litellmBudget}
          {old === "only" && budgetRequest}
        </Part>
      )}
      <RateParts total={total} models={models} />
    </SubjectCard>
  );
}

/** The limits of the signed-in user. Where the parts do not count the same keys, each says what it counts. */
export function MyRateLimits() {
  const t = useTranslations("modelRateLimits");
  const { rate, withTeamKeys, without } = useMyTotalRate();
  const models = limitsOfUser(useMyRateLimits().data ?? []);
  const callable = useMayCall();
  if (!kindsSet([rate, ...models]).length) return null;
  return (
    <SubjectCard testId="rate-limits" title={t("limits")} hint={!withTeamKeys && t("mineHint")}>
      <RateParts total={rate} totalHint={withTeamKeys ? t("allMineHint") : undefined} without={without.filter(callable)} models={models} modelsHint={withTeamKeys ? t("mineHint") : undefined} />
    </SubjectCard>
  );
}

/** What the signed-in user's personal keys spent, beside the budgets for them. */
export function MyBudgets() {
  const t = useTranslations("modelBudgets");
  const query = useMyBudgets();
  const callable = useMayCall();
  if (query.isError)
    return (
      <p role="alert" className="text-sm text-destructive">
        {t("loadError")} {query.error.message}
      </p>
    );
  const mine = query.data?.subjects.find((x) => x.scope === "user");
  if (!query.data || !mine || !hasBudget(mine)) return null;
  const total = mine.models.find((x) => x.model === ALL_MODELS);
  return (
    <SubjectCard testId="my-budgets" title={t("title")} hint={`${t("mineHint")} ${t("late")}`}>
      <BudgetTable rows={mine.models} mayCall={callable} />
      {total && <AskForBudget total={total} />}
    </SubjectCard>
  );
}
