"use client";

import { Fragment, useMemo, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { AlertCircle, ArrowRight, Boxes, DollarSign, Info, Key, Loader2, Plus, RefreshCw } from "lucide-react";
import { useDeleteKey, useMe, useModels, useMyKeys, usePersonalUsage } from "@/hooks/use-api";
import { useMyBudgets } from "@/hooks/use-model-budgets";
import { parseServerDate, useLocaleTag } from "@/lib/locale";
import { buildAccessGroupIndex } from "@/lib/access-groups";
import { oldBudget } from "@/lib/model-budgets";
import { countModels, usableFirst } from "@/lib/model-rows";
import { expandPersonalScope } from "@/lib/personal-access";
import { personalBudget, personalKeys, spendWindow, sumSpend, type SpendWindow } from "@/lib/personal-usage";
import { CopyKeyButton, DeleteKeyDialog, maskKey } from "@/components/key-actions";
import { KeyLimitsHint, KeyLimitsRow, MyBudgets, MyRateLimits, useKeyLimits } from "@/components/my-limits";
import { KeyUsageTable } from "@/components/key-usage-breakdown";
import { ModelTable } from "@/components/model-table";
import { UsageRangeFilter, UsageTotals, useUsageRange } from "@/components/usage-range";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import type { ApiKey, User } from "@/types";

const TABS = ["overview", "keys", "models", "usage"] as const;

const money = (value: number) => `$${value.toFixed(2)}`;

function formatDay(dateStr: string, localeTag: string): string {
  return parseServerDate(dateStr).toLocaleDateString(localeTag, { year: "numeric", month: "short", day: "numeric" });
}

function formatReset(dateStr: string, localeTag: string): string {
  return parseServerDate(dateStr).toLocaleDateString(localeTag, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** `30d` → `30일`. */
function useDurationLabel() {
  const t = useTranslations("teamDetail");
  const units: Record<string, string> = { d: t("unitDay"), h: t("unitHour"), m: t("unitMinute"), s: t("unitSecond") };
  return (duration: string) => {
    const match = duration.match(/^(\d+)([dhms])$/);
    return match ? `${match[1]}${units[match[2]]}` : duration;
  };
}

/** When a spend number goes back to zero, in words: the reset time, or that it never does. */
function ResetLabel({ reset }: { reset: SpendWindow }) {
  const t = useTranslations("personal");
  const localeTag = useLocaleTag();
  const duration = useDurationLabel();
  if (reset.kind === "cumulative") {
    return <span title={t("cumulativeHint")}>{t("cumulative")}</span>;
  }
  return (
    <span>
      {reset.resetAt ? formatReset(reset.resetAt, localeTag) : "-"}
      <span className="ml-1 text-xs text-muted-foreground">({t("cycle", { duration: duration(reset.duration) })})</span>
    </span>
  );
}

function Bar({ percent, alert }: { percent: number; alert?: boolean }) {
  return (
    <div className="h-2 w-full rounded-full bg-muted">
      <div
        className={`h-full rounded-full transition-all ${alert ? "bg-destructive" : "bg-primary"}`}
        style={{ width: `${percent}%` }}
      />
    </div>
  );
}

/** The models a personal key can call, by name. `known` is false while the list is not there. */
function useMyModels(me: User) {
  const { data, isError } = useModels();
  const rows = useMemo(() => {
    const byName = new Map(data?.map((m) => [m.model_name, m]));
    const label = (row: { name: string }) => byName.get(row.name)?.catalog?.display_name ?? row.name;
    return usableFirst(expandPersonalScope(me.models, buildAccessGroupIndex(data), byName, data).sort((a, b) => label(a).localeCompare(label(b))));
  }, [data, me.models]);
  return { rows, known: !!data, isError };
}

function OverviewTab({ me, keys, onShowModels }: { me: User; keys: ApiKey[]; onShowModels: () => void }) {
  const t = useTranslations("personal");
  const tb = useTranslations("modelBudgets");
  const budget = personalBudget(me);
  const mine = useMyBudgets();
  // Until the new budgets are known, LiteLLM's would look like the only one.
  const old = mine.isPending && !mine.failureCount ? "hidden" : oldBudget({ max_budget: budget.maxBudget, spend: budget.spend }, mine.data?.subjects.find((x) => x.scope === "user"));
  const reset = spendWindow(me);
  const limit = budget.maxBudget === null ? t("unlimited") : money(budget.maxBudget);
  const { rows, known } = useMyModels(me);
  const models =
    me.personal_access === "all"
      ? t("modelsAll")
      : me.personal_access === "custom"
        ? known ? t("modelsCustom", { count: countModels(rows).usable }) : "—"
        : t("modelsNone");

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-4 lg:auto-cols-fr lg:grid-flow-col lg:grid-cols-none">
        {old !== "hidden" && (
          <Card data-testid="personal-budget-card">
            <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
              <CardTitle className="text-sm font-medium">{old === "beside" ? tb("old") : t("cardBudget")}</CardTitle>
              <DollarSign className="size-4 text-muted-foreground" />
            </CardHeader>
            <CardContent className="space-y-2">
              <div className="text-2xl font-bold tabular-nums">
                {money(budget.spend)} / {limit}
              </div>
              <p className="text-xs text-muted-foreground">{t("includesTeamKeys")}</p>
              <Bar percent={budget.percent} alert={budget.exceeded} />
            </CardContent>
          </Card>
        )}
        <Card data-testid="personal-key-spend-card">
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">{t("cardKeySpend")}</CardTitle>
            <Key className="size-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold tabular-nums">{money(sumSpend(keys))}</div>
            <p className="text-xs text-muted-foreground">{t("keySpendHint", { count: keys.length })}</p>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">{t("cardModels")}</CardTitle>
            <Boxes className="size-4 text-muted-foreground" />
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{models}</div>
            <button type="button" onClick={onShowModels} className="inline-flex items-center gap-1 text-xs text-primary hover:underline">
              {t("modelsLink")}
              <ArrowRight className="size-3" />
            </button>
          </CardContent>
        </Card>
      </div>

      <MyBudgets />

      {old !== "hidden" && (
        <Card data-testid="personal-budget-detail">
          <CardHeader>
            <CardTitle className="text-base">{old === "beside" ? tb("old") : t("budgetDetail")}</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            {budget.exceeded && (
              <div className="flex items-start gap-2 rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive" role="alert">
                <AlertCircle className="mt-0.5 size-4 shrink-0" />
                <p>{t(reset.kind === "cycle" ? "exceededUntilReset" : "exceeded")}</p>
              </div>
            )}
            <div className="flex items-end justify-between gap-3">
              <div>
                <p className="text-sm text-muted-foreground">{t("budgetUsage")}</p>
                <p className="text-2xl font-bold tabular-nums">
                  {money(budget.spend)} / {limit}
                </p>
              </div>
              {budget.maxBudget !== null && (
                <p className="text-sm font-medium text-muted-foreground">{budget.percent.toFixed(1)}%</p>
              )}
            </div>
            {budget.maxBudget !== null && <Bar percent={budget.percent} alert={budget.exceeded} />}
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
              {budget.remaining !== null && (
                <>
                  <dt className="text-muted-foreground">{t("remaining")}</dt>
                  <dd className="tabular-nums">{money(budget.remaining)}</dd>
                </>
              )}
              <dt className="text-muted-foreground">{t("reset")}</dt>
              <dd>
                <ResetLabel reset={reset} />
              </dd>
            </dl>
            <div className="flex items-start gap-2 rounded-md bg-muted/50 p-3 text-xs text-muted-foreground">
              <Info className="mt-0.5 size-3.5 shrink-0" />
              <p>
                {t("budgetExplained")} {old === "beside" && tb("oldHint")}
              </p>
            </div>
          </CardContent>
        </Card>
      )}

      <MyRateLimits />
    </div>
  );
}

function KeysTab({ keys, canCreate }: { keys: ApiKey[]; canCreate: boolean }) {
  const t = useTranslations("personal");
  const tb = useTranslations("modelBudgets");
  const localeTag = useLocaleTag();
  const deleteKey = useDeleteKey();
  const limitsOf = useKeyLimits();
  const rows = keys.map((key) => {
    const limits = limitsOf(key);
    return { key, limits, old: oldBudget(key, limits?.budgets) };
  });
  const [deleting, setDeleting] = useState<string | null>(null);

  const remove = (token: string) => {
    setDeleting(token);
    deleteKey.mutate(token, { onSettled: () => setDeleting(null) });
  };
  const create = (label: string, outline?: boolean) => (
    <Button asChild size="sm" variant={outline ? "outline" : "default"}>
      <Link href="/keys/new?type=personal">
        <Plus className="size-4" />
        {label}
      </Link>
    </Button>
  );

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold">{t("keysTitle")}</h2>
        {canCreate && create(t("createKey"))}
      </div>
      {keys.length === 0 ? (
        <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed p-8">
          <Key className="size-8 text-muted-foreground" />
          <p className="text-sm text-muted-foreground">{t("keysEmpty")}</p>
          {canCreate && create(t("createFirstKey"), true)}
        </div>
      ) : (
        <div className="rounded-md border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("colAlias")}</TableHead>
                <TableHead>{t("colKey")}</TableHead>
                <TableHead className="text-right">{t("colSpend")}</TableHead>
                <TableHead>{t("colReset")}</TableHead>
                <TableHead className="hidden md:table-cell">{t("colModels")}</TableHead>
                <TableHead className="hidden md:table-cell">{t("colCreatedAt")}</TableHead>
                <TableHead className="w-12" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map(({ key, limits, old }) => (
                <Fragment key={key.token}>
                  <TableRow data-testid="personal-key-row" className={limits ? "border-0 hover:bg-transparent" : undefined}>
                    <TableCell className="font-medium">{key.key_alias || "-"}</TableCell>
                    <TableCell>
                      <div className="flex items-center gap-1">
                        <span className="font-mono text-xs text-muted-foreground">{maskKey(key.token)}</span>
                        <CopyKeyButton token={key.token} />
                      </div>
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      {money(key.spend)}
                      {old !== "hidden" && (
                        <span className="text-muted-foreground">
                          {" / "}
                          {key.max_budget === null ? t("unlimited") : money(key.max_budget)}
                        </span>
                      )}
                      {old === "beside" && <div className="text-xs text-muted-foreground">{tb("old")}</div>}
                    </TableCell>
                    <TableCell className="text-sm">
                      <ResetLabel reset={spendWindow(key)} />
                    </TableCell>
                    <TableCell className="hidden md:table-cell">
                      <Badge variant="secondary" className="gap-1">
                        <Boxes className="size-3" />
                        {key.models.length > 0 ? t("keyModelCount", { count: key.models.length }) : t("keyModelsAll")}
                      </Badge>
                    </TableCell>
                    <TableCell className="hidden text-sm text-muted-foreground md:table-cell">
                      {formatDay(key.created_at, localeTag)}
                    </TableCell>
                    <TableCell>
                      <DeleteKeyDialog keyItem={key} onDelete={remove} isDeleting={deleting === key.token} />
                    </TableCell>
                  </TableRow>
                  <KeyLimitsRow limits={limits} colSpan={7} />
                </Fragment>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      <KeyLimitsHint limits={rows.map((x) => x.limits)} />
    </div>
  );
}

function ModelsTab({ me }: { me: User }) {
  const t = useTranslations("personal");
  const tt = useTranslations("teamDetail");
  const tc = useTranslations("common");
  const { rows, known, isError } = useMyModels(me);
  const granted = !!me.personal_access && me.personal_access !== "none";
  const instead = !granted
    ? t("noAccess")
    : known
      ? rows.length === 0 && tt("noModelsToDisplay")
      : isError ? tt("modelsLoadError") : tc("loading");

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-lg font-semibold">{tt("availableModelsTab")}</h2>
        <p className="text-sm text-muted-foreground">{t("modelsHint")}</p>
      </div>
      {instead ? (
        <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed p-8">
          <Boxes className="size-8 text-muted-foreground" />
          <p className="text-sm text-muted-foreground">{instead}</p>
        </div>
      ) : (
        <div className="rounded-lg border">
          <ModelTable rows={rows} showCopyName />
        </div>
      )}
    </div>
  );
}

function UsageTab() {
  const t = useTranslations("personal");
  const range = useUsageRange();
  const { data, isLoading, isError } = usePersonalUsage(range.startDate, range.endDate);

  return (
    <div className="space-y-4">
      <UsageRangeFilter range={range} />
      <p className="text-xs text-muted-foreground">{t("usageScope")}</p>
      {data && <UsageTotals totals={data.totals} />}
      {isLoading ? (
        <div className="flex items-center justify-center py-12">
          <Loader2 className="size-5 animate-spin text-muted-foreground" />
        </div>
      ) : isError ? (
        <div className="rounded-md border border-destructive/20 bg-destructive/5 p-8 text-center text-sm text-destructive">
          {t("usageError")}
        </div>
      ) : !data || data.keys.length === 0 ? (
        <div className="rounded-md border border-dashed p-8 text-center text-sm text-muted-foreground">
          {t("usageEmpty")}
        </div>
      ) : (
        <div className="rounded-md border" data-testid="personal-usage-keys">
          <KeyUsageTable keys={data.keys} isLoading={false} showTeam={false} showPersonal={false} />
        </div>
      )}
    </div>
  );
}

/** The personal counterpart of a team page: the budget on the user row, the keys without a team
 *  and what those keys used. */
export default function PersonalDetail() {
  const t = useTranslations("personal");
  const tc = useTranslations("common");
  const requestedTab = useSearchParams().get("tab") ?? "overview";
  const activeTab = (TABS as readonly string[]).includes(requestedTab) ? requestedTab : "overview";
  function setActiveTab(tab: string) {
    const url = new URL(window.location.href);
    if (tab === "overview") url.searchParams.delete("tab");
    else url.searchParams.set("tab", tab);
    window.history.pushState(null, "", url);
  }
  const me = useMe();
  const myKeys = useMyKeys();

  const header = (
    <div>
      <div className="flex items-center gap-2">
        <h1 className="text-2xl font-bold">{t("title")}</h1>
        <Badge variant="outline">Beta</Badge>
      </div>
      <p className="mt-1 text-sm text-muted-foreground">{t("subtitle")}</p>
    </div>
  );

  if (me.isLoading || myKeys.isLoading) {
    return (
      <div className="space-y-6">
        <div className="h-8 w-48 animate-pulse rounded bg-muted" />
        <div className="h-4 w-32 animate-pulse rounded bg-muted" />
        <div className="h-64 w-full animate-pulse rounded-xl bg-muted" />
      </div>
    );
  }

  if (me.isError || myKeys.isError || !me.data) {
    const error = me.error ?? myKeys.error;
    return (
      <div className="space-y-6">
        {header}
        <div className="flex flex-col items-center gap-4 rounded-xl border border-destructive/20 bg-destructive/5 p-8">
          <AlertCircle className="size-10 text-destructive" />
          <p className="text-sm text-destructive">
            {t("loadError")} {error?.message ?? tc("unknownError")}
          </p>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              me.refetch();
              myKeys.refetch();
            }}
          >
            <RefreshCw className="size-4" />
            {tc("retry")}
          </Button>
        </div>
      </div>
    );
  }

  const keys = personalKeys(myKeys.data);
  const granted = !!me.data.personal_access && me.data.personal_access !== "none";

  // Without a grant there is nothing to manage; keys minted under an earlier grant still show.
  if (!granted && keys.length === 0) {
    return (
      <div className="space-y-6">
        {header}
        <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed p-12" data-testid="personal-no-access">
          <Key className="size-10 text-muted-foreground" />
          <p className="text-sm text-muted-foreground">{t("noAccess")}</p>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {header}
      <Separator />
      <Tabs value={activeTab} onValueChange={setActiveTab}>
        <TabsList className="h-auto! max-w-full flex-wrap">
          <TabsTrigger value="overview">{t("tabOverview")}</TabsTrigger>
          <TabsTrigger value="keys">{t("tabKeys")}</TabsTrigger>
          <TabsTrigger value="models">{t("tabModels")}</TabsTrigger>
          <TabsTrigger value="usage">{t("tabUsage")}</TabsTrigger>
        </TabsList>
        <TabsContent value="overview" className="mt-6">
          <OverviewTab me={me.data} keys={keys} onShowModels={() => setActiveTab("models")} />
        </TabsContent>
        <TabsContent value="keys" className="mt-6">
          <KeysTab keys={keys} canCreate={!!me.data.personal_keys_enabled} />
        </TabsContent>
        <TabsContent value="models" className="mt-6">
          <ModelsTab me={me.data} />
        </TabsContent>
        <TabsContent value="usage" className="mt-6">
          <UsageTab />
        </TabsContent>
      </Tabs>
    </div>
  );
}
