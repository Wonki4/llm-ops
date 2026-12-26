"use client";

// The budgets and limits of one subject as one table, with a row per model that has any.
// Every screen that sets them uses this table. The backend decides who may change it.

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Loader2, Pencil, Plus } from "lucide-react";
import { toast } from "sonner";

import { PeriodInput, useDay, usePeriodText } from "@/components/budget-period";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useLimitsTable, useSaveLimits } from "@/hooks/use-subject-limits";
import { draftOf, MONTH, periodOf } from "@/lib/budget-periods";
import { ALL_MODELS, isUsedUp, money } from "@/lib/model-budgets";
import { badCells, besideRate, besideTotal, blockedUntilReset, canGiveUp, changesOf, listedRows, litellmBudget, startEdit, withRow, type Edit, type LimitRow, type LimitsTable, type RowDraft } from "@/lib/subject-limits";
import { cn } from "@/lib/utils";

const MANY = 10;
const isPerson = (table: LimitsTable) => table.scope === "user" && table.user_id !== "";
const RATES = ["tpm", "rpm"] as const;

/** On a phone a row is a list of its cells, each with the name of its column. */
export function Cell({ name, className, children }: { name: string; className?: string; children: React.ReactNode }) {
  return (
    <TableCell
      data-label={name}
      className={cn(
        "text-right align-top break-keep whitespace-normal tabular-nums",
        "max-sm:flex max-sm:items-start max-sm:justify-between max-sm:gap-3 max-sm:py-1 max-sm:before:shrink-0 max-sm:before:font-normal max-sm:before:text-muted-foreground max-sm:before:content-[attr(data-label)]",
        className,
      )}
    >
      <div className="min-w-0 space-y-0.5">{children}</div>
    </TableCell>
  );
}

export const Note = ({ children }: { children: React.ReactNode }) => <p className="text-xs font-normal break-keep text-muted-foreground">{children}</p>;

/** The access group a value comes from. */
const From = ({ group }: { group: string | null }) => group && <p className="font-mono text-xs font-normal wrap-anywhere text-muted-foreground">{group}</p>;

/** A value that applies. Gray says that it is the default or that of a group, which is named. */
function Value({ text, own, from }: { text: string | undefined; own: boolean; from: string | null }) {
  const t = useTranslations("subjectLimits");
  return (
    <>
      <p className={own ? undefined : "font-normal text-muted-foreground"}>
        {text ?? t("noLimit")}
        {!own && !from && text && <span className="sr-only"> {t("isDefault")}</span>}
      </p>
      <From group={from} />
    </>
  );
}

function RowName({ row, table, editing }: { row: LimitRow; table: LimitsTable; editing?: boolean }) {
  const t = useTranslations("subjectLimits");
  if (row.model === ALL_MODELS)
    return (
      <>
        <p>{t("allModels")}</p>
        {isPerson(table) && (editing || row.litellm?.tpm || row.litellm?.rpm) && <Note>{t("countsTeamKeys")}</Note>}
      </>
    );
  return (
    <p className="font-mono text-xs leading-5 wrap-anywhere">
      {row.model}
      {!row.priced && (
        <Badge variant="outline" className="ml-2 font-sans" title={t("noPriceHint")}>
          {t("noPrice")}
        </Badge>
      )}
      {!row.usable && (
        <Badge variant="outline" className="ml-2 font-sans" title={t("notUsableHint")}>
          {t("notUsable")}
        </Badge>
      )}
    </p>
  );
}

function BudgetNotes({ row, table }: { row: LimitRow; table: LimitsTable }) {
  const t = useTranslations("subjectLimits");
  const day = useDay();
  const text = usePeriodText();
  const old = besideTotal(row);
  return (
    <>
      {row.model === ALL_MODELS && table.boost && <Note>{t("raised", { budget: money(table.boost.budget), date: day(table.boost.expires_at) })}</Note>}
      {old && <Note>{old.spent === null ? t("oldBudget", { budget: text.budget(old.budget, old.period) }) : t("oldBudgetSpent", { budget: text.budget(old.budget, old.period), spent: money(old.spent) })}</Note>}
    </>
  );
}

function RateNote({ row, kind }: { row: LimitRow; kind: (typeof RATES)[number] }) {
  const t = useTranslations("subjectLimits");
  const old = besideRate(row, kind);
  return old !== null && <Note>{t("oldRate", { value: old.toLocaleString() })}</Note>;
}

/** The period of a budget. One that only LiteLLM has may have another than can be chosen here, or none. */
const periodOfRow = (row: LimitRow) => row.period ?? litellmBudget(row)?.period ?? null;

function ShownRow({ row, table, hasSpend }: { row: LimitRow; table: LimitsTable; hasSpend: boolean }) {
  const t = useTranslations("subjectLimits");
  const tp = useTranslations("budgetPeriods");
  const text = usePeriodText();
  const total = row.model === ALL_MODELS;
  const raised = total && table.boost && row.budget !== null ? Math.max(row.budget, table.boost.budget) : row.budget;
  const usedUp = isUsedUp({ spent: row.spent, budget: raised });
  return (
    <TableRow className={cn("max-sm:block max-sm:py-2", total && "font-bold")}>
      <TableCell className="align-top whitespace-normal max-sm:block max-sm:py-1">
        <RowName row={row} table={table} />
      </TableCell>
      {hasSpend && (
        <Cell name={t("spent")} className={usedUp ? "text-destructive" : undefined}>
          {text.spent(row.spent ?? 0, row.window)}
          {usedUp && <span className="ml-1 text-xs whitespace-nowrap">{t("usedUp")}</span>}
        </Cell>
      )}
      <Cell name={t("budget")}>
        <Value text={row.budget === null ? undefined : text.budget(row.budget, periodOfRow(row))} own={row.own_budget} from={row.budget_from} />
        <BudgetNotes row={row} table={table} />
      </Cell>
      <Cell name={tp("again")} className="font-normal">
        {row.period ? text.again(row.window) : <span className="text-muted-foreground">-</span>}
      </Cell>
      {RATES.map((kind) => (
        <Cell key={kind} name={kind.toUpperCase()}>
          <Value text={row[kind]?.toLocaleString()} own={row.own_rate} from={row.rate_from} />
          <RateNote row={row} kind={kind} />
        </Cell>
      ))}
    </TableRow>
  );
}

// ─── Editing ──────────────────────────────────────────────────

function NumberInput({ label, value, dollar, bad, faint, ...props }: { label: string; value: string; placeholder: string; dollar?: boolean; bad: boolean; faint: boolean; disabled?: boolean; autoFocus?: boolean; onChange: (text: string) => void }) {
  return (
    <div className="relative w-28 max-md:w-30 @4xl:w-32">
      {dollar && value && <span className="absolute top-1/2 left-2.5 -translate-y-1/2 text-sm font-normal text-muted-foreground">$</span>}
      <Input
        {...props}
        aria-label={label}
        aria-invalid={bad || undefined}
        inputMode={dollar ? "decimal" : "numeric"}
        value={value}
        onChange={(e) => props.onChange(e.target.value)}
        className={cn("h-8 px-2.5 text-right font-normal tabular-nums", faint && "text-muted-foreground")}
      />
    </div>
  );
}

function EditedRow({ row, table, draft, bad, hasSpend, change }: { row: LimitRow; table: LimitsTable; draft: RowDraft; bad: string[]; hasSpend: boolean; change: (part: Partial<RowDraft>) => void }) {
  const t = useTranslations("subjectLimits");
  const tc = useTranslations("common");
  const text = usePeriodText();
  const total = row.model === ALL_MODELS;
  const name = total ? t("allModels") : row.model;
  const isDefault = !table.team_id && !table.user_id && !table.key_hash;
  const raised = total && table.boost !== null;
  const isGroup = table.scope === "group";
  const resetName = t(isGroup ? "resetGroup" : isPerson(table) ? "resetPerson" : table.scope === "team_user" && table.user_id ? "resetToCommon" : "reset");
  const samePeriod = (draft.reset ? row.other_period : periodOf(draft.period)) === row.period;
  const without = (value: number | null) => value?.toLocaleString() ?? "";
  // The group is named as long as its value stands there.
  const from = (cell: "budget" | "tpm" | "rpm", group: string | null) => <From group={draft.reset || draft[cell] !== without(row[cell]) ? null : group} />;
  const input = (cell: "budget" | "tpm" | "rpm", label: string, other: number | null, own: boolean) => (
    <NumberInput
      label={`${name} ${label}`}
      dollar={cell === "budget"}
      placeholder={draft.reset && isGroup ? "-" : t("noLimit")}
      value={draft.reset ? without(other) : draft[cell]}
      disabled={draft.reset || (raised && cell === "budget")}
      autoFocus={total && cell === "budget"}
      bad={bad.includes(`${row.model} ${cell}`)}
      faint={draft.reset || (!own && draft[cell] === without(row[cell]))}
      onChange={(typed) => change({ [cell]: typed, ...(cell === "budget" && !draft.period.choice && { period: draftOf(MONTH) }) })}
    />
  );
  return (
    <TableRow className={cn("max-sm:block max-sm:py-2", total && "font-bold")}>
      <TableCell className="align-top whitespace-normal max-sm:block max-sm:py-1 sm:pt-3.5">
        <div className="sm:min-w-28">
          <RowName row={row} table={table} editing />
          {!isDefault && !raised && canGiveUp(row) && (
            <Button type="button" variant="ghost" size="sm" className="-ml-2 h-6 px-2 text-xs font-normal text-muted-foreground" aria-label={`${name} ${draft.reset ? tc("cancel") : resetName}`} onClick={() => change({ reset: !draft.reset })}>
              {draft.reset ? tc("cancel") : resetName}
            </Button>
          )}
          {isGroup && draft.reset && <Note>{t("resetGroupHint")}</Note>}
        </div>
      </TableCell>
      {hasSpend && (
        <Cell name={t("spent")} className="sm:pt-3.5">
          {text.spent(row.spent ?? 0, row.window)}
        </Cell>
      )}
      <Cell name={t("budget")}>
        <div className="grid grid-cols-[auto_auto] justify-end justify-items-end gap-1.5 sm:@max-3xl:grid-cols-[auto]">
          {input("budget", t("budget"), row.other_budget, row.own_budget)}
          <PeriodInput
            name={name}
            draft={draft.reset ? draftOf(row.other_budget === null ? MONTH : row.other_period) : draft.period}
            before={row.period}
            other={draft.reset ? row.other_period : periodOfRow(row)}
            disabled={draft.reset || raised}
            faint={draft.reset || (!row.own_budget && periodOf(draft.period) === row.period) || (row.budget === null && !draft.budget)}
            bad={bad.includes(`${row.model} period`)}
            onChange={(period) => change({ period })}
          />
        </div>
        {from("budget", row.budget_from)}
        <BudgetNotes row={row} table={table} />
        {raised && <Note>{t("cancelRaiseFirst")}</Note>}
        {blockedUntilReset(row, draft, table.scope) && (
          <p role="status" className="ml-auto max-w-56 text-xs font-normal break-keep text-amber-700 dark:text-amber-400">
            {t(samePeriod ? "blockedUntil" : "blockedForPeriod", { spent: money(litellmBudget(row)?.spent ?? 0), date: text.again(row.window) })}
          </p>
        )}
      </Cell>
      {RATES.map((kind) => (
        <Cell key={kind} name={kind.toUpperCase()}>
          <div className="flex justify-end">{input(kind, kind.toUpperCase(), row[`other_${kind}`], row.own_rate)}</div>
          {from(kind, row.rate_from)}
          <RateNote row={row} kind={kind} />
        </Cell>
      ))}
    </TableRow>
  );
}

// ─── The table ────────────────────────────────────────────────

function LimitsForm({ table, path, title, hint, readOnly, readOnlyNote, startEditing, onCancel }: { table: LimitsTable } & Omit<Props, "bare">) {
  const t = useTranslations("subjectLimits");
  const tp = useTranslations("budgetPeriods");
  const tc = useTranslations("common");
  const editable = table.editable && !readOnly;
  const [edit, setEdit] = useState<Edit | null>(startEditing && editable ? startEdit(listedRows(table.rows)) : null);
  const [showBad, setShowBad] = useState(false);
  const [search, setSearch] = useState("");
  const close = () => {
    setEdit(null);
    setShowBad(false);
  };
  const save = useSaveLimits(path, () => {
    toast.success(t("saved"));
    close();
  });

  const [total, ...listed] = edit?.rows ?? listedRows(table.rows);
  const hasSpend = total.spent !== null;
  const bad = edit ? badCells(edit) : [];
  const changes = edit && !bad.length ? changesOf(edit) : [];
  const addable = table.rows.filter((x) => x.usable && x.model !== ALL_MODELS && !listed.some((y) => y.model === x.model));
  const asked = listed.length > MANY ? search.trim().toLowerCase() : "";
  const shown = listed.filter((x) => x.model.toLowerCase().includes(asked));
  const inherited = table.rows.some((x) => (!x.own_budget && x.budget !== null) || (!x.own_rate && (x.tpm !== null || x.rpm !== null)));

  function cancel() {
    close();
    save.reset();
    onCancel?.();
  }

  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (bad.length) {
      setSearch("");
      setShowBad(true);
      return;
    }
    if (!changes.length) return close();
    save.mutate(changes);
  }

  const columns = [t("model"), ...(hasSpend ? [t("spent")] : []), t("budget"), ...(edit ? [] : [tp("again")]), "TPM", "RPM"];
  return (
    <form onSubmit={submit} noValidate className="space-y-3" aria-label={title}>
      <div className="flex items-start justify-between gap-3">
        <div className="space-y-1">
          <h3 className="text-base leading-6 font-semibold">{title}</h3>
          <p className="text-sm break-keep text-muted-foreground">
            {hint} {edit ? t("emptyHint") : inherited && t(isPerson(table) ? "grayIsGroup" : table.scope === "team_user" && table.user_id ? "grayIsCommon" : "grayIsDefault")}
          </p>
          {!editable && readOnlyNote && <p className="text-sm break-keep text-muted-foreground">{readOnlyNote}</p>}
        </div>
        {editable && !edit && (
          <Button type="button" size="sm" variant="outline" className="shrink-0" onClick={() => setEdit(startEdit(listedRows(table.rows)))}>
            <Pencil className="size-3.5" />
            {tc("edit")}
          </Button>
        )}
      </div>
      {listed.length > MANY && <Input type="search" className="max-w-xs" value={search} onChange={(e) => setSearch(e.target.value)} placeholder={t("searchModel")} aria-label={t("searchModel")} />}
      <div className="@container rounded-lg border">
        <Table className="max-sm:block">
          <TableHeader className="max-sm:hidden">
            <TableRow>
              {columns.map((name, i) => (
                <TableHead key={name} className={i ? "text-right" : undefined}>
                  {name}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody className="max-sm:block">
            {[total, ...shown].map((row) =>
              edit ? (
                <EditedRow
                  key={row.model}
                  row={row}
                  table={table}
                  draft={edit.values[row.model]}
                  bad={showBad ? bad : []}
                  hasSpend={hasSpend}
                  change={(part) => setEdit((e) => e && { ...e, values: { ...e.values, [row.model]: { ...e.values[row.model], ...part } } })}
                />
              ) : (
                <ShownRow key={row.model} row={row} table={table} hasSpend={hasSpend} />
              ),
            )}
          </TableBody>
        </Table>
      </div>
      {asked && !shown.length && <p className="text-sm text-muted-foreground">{t("noModel")}</p>}
      {edit && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          {addable.length > 0 && (
            <FormSelect
              size="sm"
              aria-label={t("addModel")}
              value=""
              placeholder={
                <>
                  <Plus className="size-3.5" />
                  {t("addModel")}
                </>
              }
              onValueChange={(name) => {
                const row = addable.find((x) => x.model === name);
                setSearch("");
                setEdit((e) => e && row ? withRow(e, row) : e);
              }}
            >
              {addable.map((x) => (
                <FormSelectItem key={x.model} value={x.model}>
                  {x.model}
                </FormSelectItem>
              ))}
            </FormSelect>
          )}
          {isPerson(table) && <Note>{t("onlyAllowedModels")}</Note>}
          {table.scope === "group" && <Note>{t("onlyGroupModels")}</Note>}
        </div>
      )}
      {edit && (
        <div className="flex flex-wrap items-center justify-end gap-2">
          {(save.isError || (showBad && bad.length > 0)) && (
            <p role="alert" className="mr-auto text-sm break-keep text-destructive">
              {bad.length ? t("badNumber") : save.error?.message}
            </p>
          )}
          <Button type="button" variant="outline" onClick={cancel} disabled={save.isPending}>
            {tc("cancel")}
          </Button>
          <Button type="submit" disabled={save.isPending || (!changes.length && !bad.length)}>
            {save.isPending && <Loader2 className="size-4 animate-spin" />}
            {tc("save")}
          </Button>
        </div>
      )}
    </form>
  );
}

interface Props {
  /** Where the table is read and saved. */
  path: string;
  title: string;
  hint?: string;
  /** For looking at, whoever may change it elsewhere. */
  readOnly?: boolean;
  /** Said where it can only be read. */
  readOnlyNote?: React.ReactNode;
  /** Without a card around it, as in a dialog. */
  bare?: boolean;
  startEditing?: boolean;
  onCancel?: () => void;
}

export function SubjectLimits({ bare, ...props }: Props) {
  const t = useTranslations("subjectLimits");
  const query = useLimitsTable(props.path);
  const content = query.data ? (
    <LimitsForm key={props.path} table={query.data} {...props} />
  ) : (
    <div className="space-y-2">
      <h3 className="text-base leading-6 font-semibold">{props.title}</h3>
      {query.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {t("loadError")} {query.error.message}
        </p>
      ) : (
        <p aria-busy="true" className="text-sm text-muted-foreground">
          {t("loading")}
        </p>
      )}
    </div>
  );
  if (bare) return content;
  return (
    <Card data-testid="subject-limits">
      <CardContent>{content}</CardContent>
    </Card>
  );
}

/** Shown only when there is more than one page. */
export function Pager({ page, size, total, onPage }: { page: number; size: number; total: number; onPage: (page: number) => void }) {
  const t = useTranslations("subjectLimits");
  if (total <= size) return null;
  return (
    <div className="flex items-center justify-end gap-2">
      <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => onPage(page - 1)}>
        {t("previous")}
      </Button>
      <span className="text-sm text-muted-foreground tabular-nums">
        {page} / {Math.ceil(total / size)}
      </span>
      <Button type="button" variant="outline" size="sm" disabled={page * size >= total} onClick={() => onPage(page + 1)}>
        {t("next")}
      </Button>
    </div>
  );
}
