"use client";

// The budgets and limits of people, of whom there can be tens of thousands. The server looks for
// them and sorts them, and what is asked for stands in the address.

import { useEffect, useState } from "react";
import { Loader2, Search } from "lucide-react";
import { useTranslations } from "next-intl";
import Link from "next/link";
import { useSearchParams } from "next/navigation";

import { usePeriodText } from "@/components/budget-period";
import { Cell, Note, Pager, SubjectLimits } from "@/components/subject-limits";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useAccessGroups } from "@/hooks/use-api";
import { useDebounced } from "@/hooks/use-debounced";
import { usePersonalRequests } from "@/hooks/use-personal-budget-requests";
import { usePeople, usePeopleCounts } from "@/hooks/use-subject-limits";
import { ALL_MODELS, money } from "@/lib/model-budgets";
import { fullness, peopleAsked, percentOf, STATES, withPeopleAsked, type PeopleAsked, type PersonBudget, type PersonRow } from "@/lib/people-limits";
import { cn } from "@/lib/utils";

const PAGE = 20;
const LIST = "people-limits";
const COLORS = { used_up: "text-destructive", near: "text-amber-700 dark:text-amber-400" };

/** What the list is asked for. Typing replaces the address, a choice can be taken back. */
function usePeopleAsked() {
  const asked = peopleAsked(new URLSearchParams(useSearchParams().toString()));
  function ask(change: Partial<PeopleAsked>, replace = false) {
    const address = `?${withPeopleAsked(window.location.search, change)}`;
    if (replace) window.history.replaceState(null, "", address);
    else window.history.pushState(null, "", address);
  }
  return [asked, ask] as const;
}

// ─── How many ─────────────────────────────────────────────────

const COUNT = "flex flex-col items-start gap-1 rounded-lg border bg-card p-3 text-left hover:bg-muted/50";

function Count({ label, value, color }: { label: string; value: number | undefined; color?: string }) {
  return (
    <>
      <span className="text-sm text-muted-foreground">{label}</span>
      <span className={cn("text-2xl leading-8 font-semibold tabular-nums", value ? color : undefined)}>{value?.toLocaleString() ?? "-"}</span>
    </>
  );
}

/** Who needs a look. A click shows them in the list below. */
export function PeopleCounts() {
  const t = useTranslations("peopleLimits");
  const [asked, ask] = usePeopleAsked();
  const query = usePeopleCounts();
  const requests = usePersonalRequests({ status: "pending", search: "", page: 1 }, 1);
  const error = query.error ?? requests.error;
  return (
    <div className="space-y-2">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {(["used_up", "near", "own"] as const).map((state) => (
          <button
            key={state}
            type="button"
            aria-pressed={asked.state === state}
            className={cn(COUNT, asked.state === state && "border-primary ring-1 ring-primary")}
            onClick={() => {
              ask({ state: asked.state === state ? "" : state, group: "", search: "" });
              document.getElementById(LIST)?.scrollIntoView({ behavior: "smooth", block: "start" });
            }}
          >
            <Count label={t(`count_${state}`)} value={query.data?.[state]} color={state === "own" ? undefined : COLORS[state]} />
          </button>
        ))}
        <Link href="/admin/requests?type=personal&status=pending" className={COUNT}>
          <Count label={t("count_requests")} value={requests.data?.waiting} />
        </Link>
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error.message}
        </p>
      )}
    </div>
  );
}

// ─── The list ─────────────────────────────────────────────────

/** "$12.30 / $10.00", with how full it is and what kind of budget it is. */
export function BudgetOf({ of, share, model = ALL_MODELS }: { of: PersonBudget; share: number | null; model?: string }) {
  const t = useTranslations("peopleLimits");
  const tl = useTranslations("subjectLimits");
  const text = usePeriodText();
  const full = fullness(share);
  if (of.budget === null)
    return (
      <>
        <p className="text-muted-foreground">{tl("noLimit")}</p>
        {of.window && <Note>{text.spent(of.spent, of.window)}</Note>}
      </>
    );
  return (
    <>
      <p className={cn(full && "font-medium", full && COLORS[full])}>
        {money(of.spent)} / {money(of.budget)}
        {share !== null && <span className="ml-2">{percentOf(share)}%</span>}
        {full === "used_up" && <span className="ml-1 text-xs whitespace-nowrap">{tl("usedUp")}</span>}
      </p>
      <Note>{of.raised_until && of.window ? t("onceUntil", { when: text.again(of.window) }) : text.period(of.period)}</Note>
      {model !== ALL_MODELS && <p className="font-mono text-xs font-normal wrap-anywhere text-muted-foreground">{model}</p>}
    </>
  );
}

/** Where a value comes from. */
export function Origin({ of }: { of: PersonBudget }) {
  const t = useTranslations("peopleLimits");
  const tl = useTranslations("subjectLimits");
  if (of.source === "group") return t.rich("ofGroup", { group: () => <span className="font-mono text-xs wrap-anywhere">{of.group}</span> });
  if (of.source === "litellm") return t(of.budget === null ? "oldLimit" : "oldBudget");
  return of.source === "own" ? t("own") : of.source === "default" ? tl("isDefault") : <span className="text-muted-foreground">-</span>;
}

type Someone = Pick<PersonRow, "user_id" | "name" | "has_page">;

const pageOf = ({ user_id }: Someone) => `/admin/users/${encodeURIComponent(user_id)}?tab=personal`;

function Person({ person, onEdit }: { person: PersonRow; onEdit: () => void }) {
  const t = useTranslations("peopleLimits");
  const tl = useTranslations("subjectLimits");
  const tc = useTranslations("common");
  const name = person.name || person.user_id;
  return (
    <TableRow data-testid="person-limits" className="max-sm:relative max-sm:block max-sm:py-2">
      <TableCell className="align-top whitespace-normal max-sm:block max-sm:py-1 max-sm:pr-20">
        {person.has_page ? (
          <Link href={pageOf(person)} className="font-medium break-all hover:underline">
            {name}
          </Link>
        ) : (
          <span className="font-medium break-all">{name}</span>
        )}
        {person.name && <span className="block text-xs text-muted-foreground">{person.user_id}</span>}
        {!person.access && (
          <Badge variant="outline" title={t("noAccessHint")}>
            {tl("notUsable")}
          </Badge>
        )}
      </TableCell>
      <Cell name={tl("budget")}>
        <BudgetOf of={person} share={person.share} model={person.model} />
      </Cell>
      <Cell name={t("origin")} className="sm:text-left">
        <p>
          <Origin of={person} />
        </p>
        {person.own && person.source !== "own" && <Note>{t("someOwn")}</Note>}
      </Cell>
      {(["tpm", "rpm"] as const).map((kind) => (
        <Cell key={kind} name={kind.toUpperCase()}>
          {person[kind]?.toLocaleString() ?? <span className="text-muted-foreground">{tl("noLimit")}</span>}
        </Cell>
      ))}
      <TableCell className="text-right align-top max-sm:absolute max-sm:top-2 max-sm:right-0">
        <Button type="button" size="sm" variant="outline" aria-label={t("editOf", { name })} onClick={onEdit}>
          {tc("edit")}
        </Button>
      </TableCell>
    </TableRow>
  );
}

/** Finds by name or id. What is typed goes into the address once it is settled. */
export function SearchPeople({ value, onSearch }: { value: string; onSearch: (text: string) => void }) {
  const t = useTranslations("subjectLimits");
  const [text, setText] = useState(value);
  const [known, setKnown] = useState(value);
  const settled = useDebounced(text.trim(), 300);
  // The address was changed by something else, such as a click on a number above.
  if (value !== known) {
    setKnown(value);
    if (value !== settled) setText(value);
  }
  useEffect(() => {
    if (settled !== peopleAsked(new URLSearchParams(window.location.search)).search) onSearch(settled);
    // Only what is typed counts here. Another address must not bring an old text back.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settled]);
  return (
    <div className="relative w-64 max-sm:w-full">
      <Search className="absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
      <Input type="search" className="h-9 pl-8" value={text} onChange={(e) => setText(e.target.value)} placeholder={t("searchMember")} aria-label={t("searchMember")} />
    </div>
  );
}

/** Under the title of a dialog about someone: their id, and the way to their page. */
export function WhoIsIt({ person }: { person: Someone }) {
  const t = useTranslations("peopleLimits");
  return (
    <>
      {person.name && person.user_id}
      {person.name && person.has_page && " · "}
      {person.has_page && (
        <Link href={pageOf(person)} className="underline">
          {t("details")}
        </Link>
      )}
    </>
  );
}

function PersonDialog({ person, onClose }: { person: PersonRow; onClose: () => void }) {
  const t = useTranslations("subjectLimits");
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] grid-cols-[minmax(0,1fr)] overflow-y-auto sm:max-w-4xl">
        <DialogHeader>
          <DialogTitle className="break-all">{person.name || person.user_id}</DialogTitle>
          <DialogDescription>
            <WhoIsIt person={person} />
          </DialogDescription>
        </DialogHeader>
        <SubjectLimits bare startEditing path={`/api/admin/limits/users/${encodeURIComponent(person.user_id)}`} title={t("ofPerson")} hint={t("personHint")} onCancel={onClose} onSaved={onClose} />
      </DialogContent>
    </Dialog>
  );
}

export function PeopleLimits() {
  const t = useTranslations("peopleLimits");
  const tl = useTranslations("subjectLimits");
  const [asked, ask] = usePeopleAsked();
  const [editing, setEditing] = useState<PersonRow | null>(null);
  const groups = useAccessGroups();
  const query = usePeople(asked, PAGE);
  const { total = 0, items = [] } = query.data ?? {};
  const waiting = query.isPending || query.isPlaceholderData;
  const pages = Math.max(1, Math.ceil(total / PAGE));
  const beyond = !waiting && !query.isError && asked.page > pages;
  useEffect(() => {
    // The last ones of the last page are gone, or somebody kept the address of a longer list.
    if (beyond) ask({ page: pages }, true);
  }, [beyond, pages]); // eslint-disable-line react-hooks/exhaustive-deps
  const nobody = asked.search || asked.group ? "nobodyFound" : asked.state ? `nobody_${asked.state}` : "nobody";
  return (
    <Card id={LIST} className="scroll-mt-4">
      <CardContent className="space-y-3">
        <div className="space-y-1">
          <h3 className="text-base leading-6 font-semibold">{t("title")}</h3>
          <p className="text-sm break-keep text-muted-foreground">{t("hint")}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <SearchPeople value={asked.search} onSearch={(search) => ask({ search }, true)} />
          <FormSelect aria-label={t("state")} value={asked.state || "all"} className="w-36" onValueChange={(x) => ask({ state: STATES.find((state) => state === x) ?? "" })}>
            <FormSelectItem value="all">{t("everyState")}</FormSelectItem>
            {STATES.map((state) => (
              <FormSelectItem key={state} value={state}>
                {t(`state_${state}`)}
              </FormSelectItem>
            ))}
          </FormSelect>
          <FormSelect aria-label={t("group")} value={asked.group || ""} placeholder={t("everyGroup")} className="w-44" onValueChange={(group) => ask({ group })}>
            <FormSelectItem value="">{t("everyGroup")}</FormSelectItem>
            {groups.data?.groups.map(({ name }) => (
              <FormSelectItem key={name} value={name}>
                {name}
              </FormSelectItem>
            ))}
          </FormSelect>
          {waiting && !query.isError && <Loader2 aria-label={tl("loading")} className="size-4 animate-spin text-muted-foreground" />}
          <span className="ml-auto text-sm text-muted-foreground tabular-nums">{query.data && !waiting && tl("people", { count: total })}</span>
        </div>
        {query.isError && (
          <p role="alert" className="text-sm text-destructive">
            {tl("loadError")} {query.error.message}
          </p>
        )}
        {items.length > 0 && (
          <div className={cn("rounded-lg border", waiting && "opacity-60")} aria-busy={waiting}>
            <Table className="max-sm:block">
              <TableHeader className="max-sm:hidden">
                <TableRow>
                  <TableHead>{t("person")}</TableHead>
                  <TableHead className="text-right">{tl("budget")}</TableHead>
                  <TableHead>{t("origin")}</TableHead>
                  <TableHead className="text-right">TPM</TableHead>
                  <TableHead className="text-right">RPM</TableHead>
                  <TableHead className="w-16" />
                </TableRow>
              </TableHeader>
              <TableBody className="max-sm:block">
                {items.map((person) => (
                  <Person key={person.user_id} person={person} onEdit={() => setEditing(person)} />
                ))}
              </TableBody>
            </Table>
          </div>
        )}
        {query.data && !items.length && !beyond && <p className="rounded-lg border border-dashed p-4 text-sm break-keep text-muted-foreground">{t(nobody)}</p>}
        <Pager page={asked.page} size={PAGE} total={total} onPage={(page) => ask({ page })} />
        {editing && <PersonDialog person={editing} onClose={() => setEditing(null)} />}
      </CardContent>
    </Card>
  );
}
