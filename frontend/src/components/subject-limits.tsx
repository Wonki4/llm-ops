"use client";

// The budgets and limits of one subject as one table, with a row per model.
// Every screen that sets them uses this table. The backend decides who may change it.

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Loader2, Pencil } from "lucide-react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useLimitsTable, useSaveLimits } from "@/hooks/use-subject-limits";
import { useLocaleTag } from "@/lib/locale";
import { ALL_MODELS, isUsedUp, money } from "@/lib/model-budgets";
import { badCells, besideTotal, blockedUntilReset, changesOf, draftOf, litellmBudget, type Draft, type LimitRow, type LimitsTable, type RowDraft } from "@/lib/subject-limits";
import { cn } from "@/lib/utils";

const MANY = 10;
const RATES = ["tpm", "rpm"] as const;

function useDay() {
  const tag = useLocaleTag();
  /** "January 1". The first of a month comes as a date, the end of a raise as a moment. */
  return (date: string) => new Date(date).toLocaleDateString(tag, { month: "long", day: "numeric", timeZone: date.length === 10 ? "UTC" : undefined });
}

/** On a phone a row is a list of its cells, each with the name of its column. */
function Cell({ name, className, children }: { name: string; className?: string; children: React.ReactNode }) {
  return (
    <TableCell
      data-label={name}
      className={cn(
        "text-right align-top whitespace-normal tabular-nums",
        "max-sm:flex max-sm:items-start max-sm:justify-between max-sm:gap-4 max-sm:py-1 max-sm:before:font-normal max-sm:before:text-muted-foreground max-sm:before:content-[attr(data-label)]",
        className,
      )}
    >
      <div className="min-w-0 space-y-0.5">{children}</div>
    </TableCell>
  );
}

/** A value that applies. Gray says that it is the default. */
function Value({ text, own }: { text: string | undefined; own: boolean }) {
  const t = useTranslations("subjectLimits");
  return (
    <p className={own ? undefined : "font-normal text-muted-foreground"}>
      {text ?? t("noLimit")}
      {!own && text && <span className="sr-only"> {t("isDefault")}</span>}
    </p>
  );
}

const Note = ({ children }: { children: React.ReactNode }) => <p className="text-xs font-normal break-keep text-muted-foreground">{children}</p>;

function RowName({ row, table }: { row: LimitRow; table: LimitsTable }) {
  const t = useTranslations("subjectLimits");
  if (row.model === ALL_MODELS)
    return (
      <>
        <p>{t("allModels")}</p>
        {table.scope === "user" && table.user_id && <Note>{t("countsTeamKeys")}</Note>}
        {!table.total_rate && <Note>{t("noTotalRate")}</Note>}
      </>
    );
  return (
    <p className="font-mono text-xs leading-5 break-all">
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
  const old = besideTotal(row);
  return (
    <>
      {row.model === ALL_MODELS && table.boost && <Note>{t("raised", { budget: money(table.boost.budget), date: day(table.boost.expires_at) })}</Note>}
      {old && <Note>{old.spent === null ? t("oldBudget", { budget: money(old.budget) }) : t("oldBudgetSpent", { budget: money(old.budget), spent: money(old.spent) })}</Note>}
    </>
  );
}

function ShownRow({ row, table, hasSpend }: { row: LimitRow; table: LimitsTable; hasSpend: boolean }) {
  const t = useTranslations("subjectLimits");
  const total = row.model === ALL_MODELS;
  const raised = total && table.boost && row.budget !== null ? Math.max(row.budget, table.boost.budget) : row.budget;
  const usedUp = isUsedUp({ spent: row.spent, budget: raised });
  const old = total ? null : (row.litellm as { tpm: number | null; rpm: number | null } | null);
  return (
    <TableRow className={cn("max-sm:block max-sm:py-2", total && "font-bold")}>
      <TableCell className="align-top whitespace-normal max-sm:block max-sm:py-1">
        <RowName row={row} table={table} />
      </TableCell>
      {hasSpend && (
        <Cell name={t("spent")} className={usedUp ? "text-destructive" : undefined}>
          {money(row.spent ?? 0)}
          {usedUp && <span className="ml-1 text-xs whitespace-nowrap">{t("usedUp")}</span>}
        </Cell>
      )}
      <Cell name={t("budget")}>
        <Value text={row.budget === null ? undefined : money(row.budget)} own={row.own_budget} />
        <BudgetNotes row={row} table={table} />
      </Cell>
      {RATES.map((kind) => (
        <Cell key={kind} name={kind.toUpperCase()}>
          {total && !table.total_rate ? <span className="font-normal text-muted-foreground">-</span> : <Value text={row[kind]?.toLocaleString()} own={row.own_rate} />}
          {old?.[kind] != null && <Note>{t("oldRate", { value: old[kind].toLocaleString() })}</Note>}
        </Cell>
      ))}
    </TableRow>
  );
}

// ─── Editing ──────────────────────────────────────────────────

function NumberInput({ label, value, dollar, bad, faint, ...props }: { label: string; value: string; dollar?: boolean; bad: boolean; faint: boolean; disabled?: boolean; autoFocus?: boolean; onChange: (text: string) => void }) {
  const t = useTranslations("subjectLimits");
  return (
    <div className="relative w-32">
      {dollar && value && <span className="absolute top-1/2 left-2.5 -translate-y-1/2 text-sm font-normal text-muted-foreground">$</span>}
      <Input
        {...props}
        aria-label={label}
        aria-invalid={bad || undefined}
        inputMode={dollar ? "decimal" : "numeric"}
        placeholder={t("noLimit")}
        value={value}
        onChange={(e) => props.onChange(e.target.value)}
        className={cn("h-8 text-right font-normal tabular-nums", faint && "text-muted-foreground")}
      />
    </div>
  );
}

function EditedRow({ row, table, draft, bad, hasSpend, change }: { row: LimitRow; table: LimitsTable; draft: RowDraft; bad: string[]; hasSpend: boolean; change: (part: Partial<RowDraft>) => void }) {
  const t = useTranslations("subjectLimits");
  const tc = useTranslations("common");
  const day = useDay();
  const total = row.model === ALL_MODELS;
  const name = total ? t("allModels") : row.model;
  const isDefault = !table.team_id && !table.user_id && !table.key_hash;
  const raised = total && table.boost !== null;
  const resetName = t(table.scope === "team_user" && table.user_id ? "resetToCommon" : "reset");
  const without = (value: number | null) => value?.toLocaleString() ?? "";
  const input = (cell: "budget" | "tpm" | "rpm", label: string, other: number | null, own: boolean) => (
    <NumberInput
      label={`${name} ${label}`}
      dollar={cell === "budget"}
      value={draft.reset ? without(other) : draft[cell]}
      disabled={draft.reset || (raised && cell === "budget")}
      autoFocus={total && cell === "budget"}
      bad={bad.includes(`${row.model} ${cell}`)}
      faint={draft.reset || (!own && draft[cell] === without(row[cell]))}
      onChange={(text) => change({ [cell]: text })}
    />
  );
  return (
    <TableRow className={cn("max-sm:block max-sm:py-2", total && "font-bold")}>
      <TableCell className="align-top whitespace-normal max-sm:block max-sm:py-1 sm:pt-3.5">
        <RowName row={row} table={table} />
      </TableCell>
      {hasSpend && (
        <Cell name={t("spent")} className="sm:pt-3.5">
          {money(row.spent ?? 0)}
        </Cell>
      )}
      <Cell name={t("budget")}>
        <div className="flex justify-end">{input("budget", t("budget"), row.other_budget, row.own_budget)}</div>
        <BudgetNotes row={row} table={table} />
        {raised && <Note>{t("cancelRaiseFirst")}</Note>}
        {blockedUntilReset(row, draft) && (
          <p role="status" className="ml-auto max-w-56 text-xs font-normal break-keep text-amber-700 dark:text-amber-400">
            {t("blockedUntil", { spent: money(litellmBudget(row)?.spent ?? 0), date: day(table.starts_again) })}
          </p>
        )}
      </Cell>
      {RATES.map((kind) => (
        <Cell key={kind} name={kind.toUpperCase()}>
          {total && !table.total_rate ? (
            <span className="font-normal text-muted-foreground">-</span>
          ) : (
            <div className="flex justify-end">{input(kind, kind.toUpperCase(), row[`other_${kind}`], row.own_rate)}</div>
          )}
        </Cell>
      ))}
      <TableCell className="text-right align-top max-sm:block max-sm:py-1">
        {!isDefault && !raised && (row.own_budget || row.own_rate) && (
          <Button type="button" variant="ghost" size="sm" aria-label={`${name} ${draft.reset ? tc("cancel") : resetName}`} onClick={() => change({ reset: !draft.reset })}>
            {draft.reset ? tc("cancel") : resetName}
          </Button>
        )}
      </TableCell>
    </TableRow>
  );
}

// ─── The table ────────────────────────────────────────────────

const says = (row: LimitRow) => !row.usable || !!row.spent || [row.budget, row.tpm, row.rpm, row.litellm].some((x) => x !== null) || row.own_budget || row.own_rate;

function LimitsForm({ table, path, title, hint, readOnly, readOnlyNote, startEditing, onCancel }: { table: LimitsTable } & Omit<Props, "bare">) {
  const t = useTranslations("subjectLimits");
  const tc = useTranslations("common");
  const day = useDay();
  const editable = table.editable && !readOnly;
  const [draft, setDraft] = useState<Draft | null>(startEditing && editable ? draftOf(table.rows) : null);
  const [showBad, setShowBad] = useState(false);
  const [search, setSearch] = useState("");
  const [all, setAll] = useState(false);
  const save = useSaveLimits(path);

  const [total, ...models] = table.rows;
  const hasSpend = total.spent !== null;
  const bad = draft ? badCells(table.rows, draft) : [];
  const changes = draft && !bad.length ? changesOf(table.rows, draft) : [];
  const asked = search.trim().toLowerCase();
  const found = models.filter((x) => x.model.toLowerCase().includes(asked));
  const few = models.length > MANY && !draft && !asked && !all;
  const shown = few ? found.filter(says) : found;
  const inherited = table.rows.some((x) => (!x.own_budget && x.budget !== null) || (!x.own_rate && (x.tpm !== null || x.rpm !== null)));

  function close() {
    setDraft(null);
    setShowBad(false);
    save.reset();
  }

  function cancel() {
    close();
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
    save.mutate(changes, {
      onSuccess: () => {
        toast.success(t("saved"));
        close();
      },
    });
  }

  const columns = [t("model"), ...(hasSpend ? [t("spent")] : []), t("budget"), "TPM", "RPM"];
  return (
    <form onSubmit={submit} noValidate className="space-y-3" aria-label={title}>
      <div className="flex items-start justify-between gap-3">
        <div className="space-y-1">
          <h3 className="text-base leading-6 font-semibold">{title}</h3>
          <p className="text-sm break-keep text-muted-foreground">
            {hint} {hasSpend && t("startsAgain", { date: day(table.starts_again) })} {draft ? t("emptyHint") : inherited && t(table.scope === "team_user" && table.user_id ? "grayIsCommon" : "grayIsDefault")}
          </p>
          {!editable && readOnlyNote && <p className="text-sm break-keep text-muted-foreground">{readOnlyNote}</p>}
        </div>
        {editable && !draft && (
          <Button type="button" size="sm" variant="outline" className="shrink-0" onClick={() => setDraft(draftOf(table.rows))}>
            <Pencil className="size-3.5" />
            {tc("edit")}
          </Button>
        )}
      </div>
      {models.length > MANY && <Input type="search" className="max-w-xs" value={search} onChange={(e) => setSearch(e.target.value)} placeholder={t("searchModel")} aria-label={t("searchModel")} />}
      <div className="rounded-lg border">
        <Table className="max-sm:block">
          <TableHeader className="max-sm:hidden">
            <TableRow>
              {columns.map((name, i) => (
                <TableHead key={name} className={i ? "text-right" : undefined}>
                  {name}
                </TableHead>
              ))}
              {draft && <TableHead className="w-28" />}
            </TableRow>
          </TableHeader>
          <TableBody className="max-sm:block">
            {[total, ...shown].map((row) =>
              draft ? (
                <EditedRow
                  key={row.model}
                  row={row}
                  table={table}
                  draft={draft[row.model]}
                  bad={showBad ? bad : []}
                  hasSpend={hasSpend}
                  change={(part) => setDraft((d) => d && { ...d, [row.model]: { ...d[row.model], ...part } })}
                />
              ) : (
                <ShownRow key={row.model} row={row} table={table} hasSpend={hasSpend} />
              ),
            )}
          </TableBody>
        </Table>
      </div>
      {asked && !found.length && <p className="text-sm text-muted-foreground">{t("noModel")}</p>}
      {models.length > MANY && !draft && !asked && (all || shown.length < models.length) && (
        <button type="button" className="text-sm text-primary hover:underline" onClick={() => setAll(!all)}>
          {all ? t("fewerModels") : t("moreModels", { count: models.length - shown.length })}
        </button>
      )}
      {draft && (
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
