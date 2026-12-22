"use client";

import { Fragment, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { Loader2, Plus } from "lucide-react";
import { toast } from "sonner";

import { cleanTarget, EVERYONE, missingInTarget, ModelInput, RuleActions, SubjectFields, targetName, type RuleTarget, type TargetChoices } from "@/components/subject-fields";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useAppliedBudgets, useDeleteBudget, useModelBudgets, useSaveBudget } from "@/hooks/use-model-budgets";
import { useModelConnections } from "@/hooks/use-model-connections";
import { useLocaleTag } from "@/lib/locale";
import { ALL_MODELS, isUsedUp, money, parseMoney, rulesOf, type BudgetRow, type BudgetSubject, type ModelBudget } from "@/lib/model-budgets";
import { changeableSubject, ownsRule, RATE_LIMIT_SCOPES, replaced, type RateLimitPage, type RateLimitScope } from "@/lib/model-rate-limits";

export type Texts = ReturnType<typeof useTranslations<"modelBudgets">>;

const asText = (value: number | null) => (value === null ? "" : String(value));

function Budget({ value, t }: { value: number | null; t: Texts }) {
  return value === null ? <span className="font-normal text-muted-foreground">{t("unlimited")}</span> : money(value);
}

function ModelName({ model, t }: { model: string; t: Texts }) {
  return model === ALL_MODELS ? <span className="font-bold">{t("allModels")}</span> : <span className="font-mono text-xs">{model}</span>;
}

/** "January 1", from the date the backend sends. */
export function useStartsAgain() {
  const tag = useLocaleTag();
  return (date: string) => new Date(date).toLocaleDateString(tag, { month: "long", day: "numeric", timeZone: "UTC" });
}

function MoneyInput({ id, value, onChange, t }: { id: string; value: string; onChange: (text: string) => void; t: Texts }) {
  return (
    <div className="w-44 space-y-1">
      <Label htmlFor={id}>{t("perMonth")}</Label>
      <div className="relative">
        {value && <span className="absolute top-1/2 left-3 -translate-y-1/2 text-sm text-muted-foreground">$</span>}
        <Input
          id={id}
          className={value && "pl-6"}
          inputMode="decimal"
          value={value}
          placeholder={t("unlimited")}
          aria-invalid={parseMoney(value) === undefined || undefined}
          onChange={(e) => onChange(e.target.value)}
        />
      </div>
    </div>
  );
}

// ─── One exception ────────────────────────────────────────────

type Draft = RuleTarget & { budget: string };

interface Choices extends TargetChoices {
  /** Budgets to start a new exception from. */
  budgets: (RuleTarget & { budget: number | null })[];
}

function BudgetDialog({ start, editing, choices, onClose }: { start: Draft; editing: string | null; choices: Choices; onClose: () => void }) {
  const t = useTranslations("modelBudgets");
  const shared = useTranslations("modelRateLimits");
  const tc = useTranslations("common");
  // A new exception starts from the budget it replaces, until an amount is typed.
  const [typed, setTyped] = useState(editing !== null);
  const filled = (d: Draft): Draft => ({ ...d, budget: asText(replaced(choices.budgets, d)?.budget ?? null) });
  const [draft, setDraft] = useState(() => (typed ? start : filled(start)));
  const [search, setSearch] = useState("");
  const [error, setError] = useState<string | null>(null);
  const save = useSaveBudget();
  const change = (part: Partial<Draft>) => setDraft((d) => (typed ? { ...d, ...part } : filled({ ...d, ...part })));

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const budget = parseMoney(draft.budget);
    if (budget === undefined) return setError(t("badAmount"));
    const missing = missingInTarget(draft, choices.fixed, search);
    if (missing) return setError(shared(missing));
    save.mutate(
      { ...cleanTarget(draft), budget },
      {
        onSuccess: () => {
          toast.success(t("saved"));
          onClose();
        },
        onError: (e) => setError(e.message),
      },
    );
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <form onSubmit={submit} className="space-y-4">
          <DialogHeader>
            <DialogTitle>{editing ? t("changeBudget") : t("addException")}</DialogTitle>
            <DialogDescription>{editing ?? t("exceptionsHint")}</DialogDescription>
          </DialogHeader>
          {!editing && (
            <>
              {choices.fixed.model === undefined && (
                <div className="space-y-1">
                  <Label htmlFor="budget-over">{t("over")}</Label>
                  <FormSelect id="budget-over" value={draft.model === ALL_MODELS ? "all" : "one"} onValueChange={(v) => change({ model: v === "all" ? ALL_MODELS : "" })}>
                    <FormSelectItem value="all">{t("allModels")}</FormSelectItem>
                    <FormSelectItem value="one">{t("oneModel")}</FormSelectItem>
                  </FormSelect>
                </div>
              )}
              {choices.fixed.model === undefined && draft.model !== ALL_MODELS && <ModelInput value={draft.model} onChange={(model) => change({ model })} />}
              <SubjectFields target={draft} choices={choices} onChange={change} search={search} onSearch={setSearch} scopeLabel={t("scope")} />
            </>
          )}
          <MoneyInput
            id="budget"
            value={draft.budget}
            onChange={(budget) => {
              setTyped(true);
              setDraft((d) => ({ ...d, budget }));
            }}
            t={t}
          />
          <p className="text-xs text-muted-foreground">{t("amountHint")}</p>
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              {tc("cancel")}
            </Button>
            <Button type="submit" disabled={save.isPending}>
              {save.isPending && <Loader2 className="size-4 animate-spin" />}
              {tc("save")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function RowActions({ name, onEdit, ruleId }: { name: string; onEdit: () => void; ruleId?: string }) {
  const t = useTranslations("modelBudgets");
  return <RuleActions name={name} change={t("changeOf", { name })} onEdit={onEdit} ruleId={ruleId} remove={useDeleteBudget()} removeConfirm={t("removeConfirm", { name })} />;
}

// ─── The budgets of one model, or over all models ─────────────

function DefaultRow({ model, scope, rule }: { model: string; scope: RateLimitScope; rule?: ModelBudget }) {
  const t = useTranslations("modelBudgets");
  const shared = useTranslations("modelRateLimits");
  const tc = useTranslations("common");
  const [text, setText] = useState(asText(rule?.budget ?? null));
  const save = useSaveBudget();
  const budget = parseMoney(text);
  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (budget === undefined) return;
    save.mutate({ ...EVERYONE, model, scope, budget }, { onSuccess: () => toast.success(t("saved")), onError: (e) => toast.error(e.message) });
  }
  return (
    <form onSubmit={submit} className="flex flex-wrap items-end gap-4 border-b py-4 last:border-0">
      <div className="min-w-56 flex-1">
        <p className="font-medium">{t(`each_${scope}`)}</p>
        <p className="text-xs text-muted-foreground">{shared(`scopeHint_${scope}`)}</p>
      </div>
      <MoneyInput id={`budget-${scope}`} value={text} onChange={setText} t={t} />
      <Button type="submit" variant="outline" disabled={budget === undefined || budget === (rule?.budget ?? null) || save.isPending}>
        {tc("save")}
      </Button>
      {budget === undefined && (
        <p role="alert" className="w-full text-right text-xs text-destructive">
          {t("badAmount")}
        </p>
      )}
    </form>
  );
}

/** Without a price nothing adds up, and a budget would never be reached. */
function NoPrice({ model, t }: { model: string; t: Texts }) {
  const connections = useModelConnections(model).data;
  if (!connections?.length || connections.some((c) => Object.values(c.prices).some(Boolean))) return null;
  return (
    <p role="status" className="rounded-md border border-amber-500/50 bg-amber-500/10 px-3 py-2 text-sm">
      {t("noPrice")}
    </p>
  );
}

/** The budgets of one model, or with `*` those over all models: the defaults for everyone and the exceptions. */
export function ModelBudgets({ model }: { model: string }) {
  const t = useTranslations("modelBudgets");
  const shared = useTranslations("modelRateLimits");
  const query = useModelBudgets(model);
  const [dialog, setDialog] = useState<{ start: Draft; editing: string | null } | null>(null);
  const total = model === ALL_MODELS;

  const isDefault = (r: ModelBudget) => !r.team_id && !r.user_id && !r.key_hash;
  const order = (r: ModelBudget) => RATE_LIMIT_SCOPES.indexOf(r.scope);
  const exceptions = query.data?.filter((r) => !isDefault(r)).sort((a, b) => order(a) - order(b)) ?? [];
  const empty: Draft = { ...EVERYONE, model, scope: "user", budget: "" };
  return (
    <div className="max-w-4xl space-y-6" data-testid="model-budgets">
      <div className="space-y-2">
        <h2 className="text-lg font-semibold">{total ? t("totalTitle") : t("title")}</h2>
        <p className="text-sm text-muted-foreground">
          {total ? t("totalHint") : t("hint")} {shared("needsRedis")}
        </p>
        {!total && <NoPrice model={model} t={t} />}
      </div>
      {query.isPending && <p aria-busy="true">{t("loading")}</p>}
      {query.isError && <p role="alert">{query.error.message}</p>}
      {query.data && (
        <>
          <section className="space-y-2">
            <h3 className="font-semibold">{t("defaults")}</h3>
            <p className="text-sm text-muted-foreground">{shared("defaultsHint")}</p>
            <div className="rounded-lg border px-4">
              {RATE_LIMIT_SCOPES.map((scope) => {
                const rule = query.data.find((r) => r.scope === scope && isDefault(r));
                return <DefaultRow key={`${scope}-${rule?.updated_at}`} model={model} scope={scope} rule={rule} />;
              })}
            </div>
          </section>
          <section className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="font-semibold">{shared("exceptions")}</h3>
                <p className="text-sm text-muted-foreground">
                  {t("exceptionsHint")} {shared("keyExceptionsHint")}
                </p>
              </div>
              <Button size="sm" onClick={() => setDialog({ start: empty, editing: null })}>
                <Plus className="size-4" />
                {t("addException")}
              </Button>
            </div>
            {exceptions.length === 0 ? (
              <p className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">{shared("noExceptions")}</p>
            ) : (
              <div className="rounded-lg border">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>{t("scope")}</TableHead>
                      <TableHead>{shared("target")}</TableHead>
                      <TableHead className="text-right">{t("perMonth")}</TableHead>
                      <TableHead>{shared("changedBy")}</TableHead>
                      <TableHead className="w-20" />
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {exceptions.map((r) => {
                      const name = targetName(r, shared);
                      return (
                        <TableRow key={r.id}>
                          <TableCell>{shared(`scope_${r.scope}`)}</TableCell>
                          <TableCell>
                            {name} {r.key_owner && <span className="text-muted-foreground">{r.key_owner}</span>}
                          </TableCell>
                          <TableCell className="text-right tabular-nums">
                            <Budget value={r.budget} t={t} />
                          </TableCell>
                          <TableCell className="text-sm text-muted-foreground">{r.updated_by}</TableCell>
                          <TableCell>
                            <RowActions
                              name={name}
                              ruleId={r.id}
                              onEdit={() => setDialog({ start: { ...r, budget: asText(r.budget) }, editing: `${shared(`scope_${r.scope}`)} · ${name}` })}
                            />
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              </div>
            )}
          </section>
        </>
      )}
      {dialog && (
        <BudgetDialog {...dialog} choices={{ fixed: { model }, scopes: ["user", "team_user", "team"], budgets: query.data ?? [] }} onClose={() => setDialog(null)} />
      )}
    </div>
  );
}

// ─── A user's or a team's page ────────────────────────────────

/** What was spent, in red once the gateway blocks. */
export function Spent({ row, t }: { row: BudgetRow; t: Texts }) {
  if (row.spent === null) return <span className="text-muted-foreground">-</span>;
  if (!isUsedUp(row)) return money(row.spent);
  return (
    <span className="text-destructive">
      {money(row.spent)} <span className="text-xs whitespace-nowrap">{t("usedUp")}</span>
    </span>
  );
}

function SubjectRows({ subject, children }: { subject: BudgetSubject; children: (row: BudgetRow) => React.ReactNode }) {
  const t = useTranslations("modelBudgets");
  const shared = useTranslations("modelRateLimits");
  return (
    <>
      <TableRow className="bg-muted/40 hover:bg-muted/40">
        <TableCell colSpan={5} className="text-xs font-medium">
          {shared(`scope_${subject.scope}`)} · {targetName(subject, shared)}
        </TableCell>
      </TableRow>
      {subject.models.map((row) => (
        <TableRow key={row.model}>
          <TableCell>
            <ModelName model={row.model} t={t} />
          </TableCell>
          <TableCell className="text-right tabular-nums">
            <Spent row={row} t={t} />
          </TableCell>
          <TableCell className="text-right tabular-nums">
            <Budget value={row.budget} t={t} />
          </TableCell>
          <TableCell>{row.source && <Badge variant={row.source === "exception" ? "secondary" : "outline"}>{t(`source_${row.source}`)}</Badge>}</TableCell>
          <TableCell>{children(row)}</TableCell>
        </TableRow>
      ))}
    </>
  );
}

/** What a user or a team spent this month beside the budgets, with exceptions for them. Super users only. */
export function AppliedBudgets({ page, teams, keys }: { page: RateLimitPage; teams?: { id: string; name: string }[]; keys?: { id: string; name: string }[] }) {
  const t = useTranslations("modelBudgets");
  const shared = useTranslations("modelRateLimits");
  const startsAgain = useStartsAgain();
  const query = useAppliedBudgets(page);
  const [dialog, setDialog] = useState<{ start: Draft; editing: string | null } | null>(null);
  const ofTeam = page.teamId !== undefined;
  const fixed: Partial<RuleTarget> = ofTeam ? { team_id: page.teamId } : { user_id: page.userId };
  const scopes: RateLimitScope[] = ofTeam ? ["team", "team_user"] : ["user", "team_user", "key"];
  const empty: Draft = { ...EVERYONE, model: ALL_MODELS, budget: "", ...fixed, scope: scopes[0] };

  function actions(subject: BudgetSubject, row: BudgetRow) {
    const changeable = changeableSubject(subject, page);
    const name = `${targetName(subject, shared)} ${row.model === ALL_MODELS ? t("allModels") : row.model}`;
    if (!changeable)
      return subject.scope === "team" ? (
        <Link className="text-xs underline" href={`/admin/teams/${encodeURIComponent(subject.team_id)}?tab=budget`}>
          {shared("onTeamPage")}
        </Link>
      ) : null;
    const mine = row.source !== null && ownsRule({ ...subject, source: row.source }, page);
    return (
      <RowActions
        name={name}
        ruleId={mine ? (row.rule_id ?? undefined) : undefined}
        onEdit={() =>
          setDialog({
            start: { ...changeable, model: row.model, scope: subject.scope, budget: asText(row.budget) },
            editing: `${shared(`scope_${subject.scope}`)} · ${name}`,
          })
        }
      />
    );
  }

  return (
    <Card data-testid="applied-budgets">
      <CardHeader className="flex flex-col items-start justify-between gap-3 sm:flex-row">
        <div className="space-y-1">
          <CardTitle className="text-base">{t("title")}</CardTitle>
          <p className="text-sm text-muted-foreground">
            {t("hint")} {query.data && t("startsAgain", { date: startsAgain(query.data.starts_again) })} {t("late")}
          </p>
        </div>
        <Button size="sm" className="shrink-0" onClick={() => setDialog({ start: empty, editing: null })}>
          <Plus className="size-4" />
          {t("addException")}
        </Button>
      </CardHeader>
      <CardContent>
        {query.isPending && <p aria-busy="true">{t("loading")}</p>}
        {query.isError && <p role="alert">{query.error.message}</p>}
        {query.data?.subjects.length === 0 && <p className="text-sm text-muted-foreground">{t("noBudgets")}</p>}
        {!!query.data?.subjects.length && (
          <div className="rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{shared("model")}</TableHead>
                  <TableHead className="text-right">{t("spent")}</TableHead>
                  <TableHead className="text-right">{t("budget")}</TableHead>
                  <TableHead>{shared("source")}</TableHead>
                  <TableHead className="w-20" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {query.data.subjects.map((subject) => (
                  <Fragment key={`${subject.scope}-${subject.team_id}-${subject.user_id}-${subject.key_hash}`}>
                    <SubjectRows subject={subject}>{(row) => actions(subject, row)}</SubjectRows>
                  </Fragment>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </CardContent>
      {dialog && (
        <BudgetDialog {...dialog} choices={{ fixed, scopes, teams, keys, budgets: rulesOf(query.data?.subjects ?? []) }} onClose={() => setDialog(null)} />
      )}
    </Card>
  );
}
