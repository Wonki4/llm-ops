"use client";

// The requests of people for a larger budget of their personal keys, for a super user to answer.
// The server looks for them, and what is asked for stands in the address.

import { useEffect, useId, useState } from "react";
import { Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { useSearchParams } from "next/navigation";
import { toast } from "sonner";

import { useDay, usePeriodText } from "@/components/budget-period";
import { BudgetOf, Origin, SearchPeople, WhoIsIt } from "@/components/people-limits";
import { AmountInput, RequestStatusBadge, TEXTAREA, Wanted } from "@/components/personal-budget-request";
import { Cell, Note, OnceOrForGood, Pager } from "@/components/subject-limits";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { usePortalSettings, useUpdatePortalSettings } from "@/hooks/use-api";
import { useAnswerMany, useAnswerRequest, useEarlierRequests, usePersonalRequests, type Answer } from "@/hooks/use-personal-budget-requests";
import type { BulkItemResult, BulkProgress } from "@/lib/bulk-review";
import { parseMoney } from "@/lib/model-budgets";
import { amountOf, changedPeriod, leastOf, requestsAsked, STATUSES, withRequestsAsked, type AskedRequest, type PersonalRequest, type RequestsAsked } from "@/lib/personal-budget-requests";
import { cn } from "@/lib/utils";

const PAGE = 20;

const nameOf = (request: AskedRequest) => request.name || request.user_id;

function Now({ request }: { request: AskedRequest }) {
  const t = useTranslations("personalRequests");
  const { now } = request;
  if (!now) return <span className="text-muted-foreground">{request.status === "pending" ? t("nowUnknown") : "-"}</span>;
  return <BudgetOf of={now} share={now.budget ? now.spent / now.budget : null} />;
}

/** Why approving does not help: the budget is for another period by now, or other budgets keep the person blocked. */
function InTheWay({ request }: { request: AskedRequest }) {
  const t = useTranslations("personalRequests");
  const text = usePeriodText();
  const { models, old } = request.blocked_by ?? { models: [], old: false };
  const period = changedPeriod(request);
  if (!period && !models.length && !old) return null;
  return (
    <div className="space-y-1 rounded-md border border-amber-600/40 bg-amber-50 p-3 text-sm break-keep text-amber-800 dark:bg-amber-950/30 dark:text-amber-300">
      {period && <p>{t("changedPeriod", { before: text.period(request.period), after: text.period(period) })}</p>}
      {models.length > 0 && <p>{t("blockedByModels", { models: models.join(", ") })}</p>}
      {old && <p>{t("blockedByOld")}</p>}
    </div>
  );
}

// ─── One request ──────────────────────────────────────────────

function Earlier({ id }: { id: string }) {
  const t = useTranslations("personalRequests");
  const day = useDay();
  const query = useEarlierRequests(id);
  return (
    <section className="space-y-1.5 text-sm">
      <h3 className="font-medium">{t("earlier")}</h3>
      {query.isPending && <Loader2 aria-label={t("loading")} className="size-4 animate-spin text-muted-foreground" />}
      {query.isError && (
        <p role="alert" className="text-destructive">
          {query.error.message}
        </p>
      )}
      {query.data?.length === 0 && <p className="text-muted-foreground">{t("noEarlier")}</p>}
      {query.data && query.data.length > 0 && (
        <ul className="divide-y rounded-md border">
          {query.data.map((x) => (
            <li key={x.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2">
              <Wanted of={x} />
              <span className="ml-auto text-xs text-muted-foreground">{day(x.created_at)}</span>
              <RequestStatusBadge status={x.status} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function AnswerForm({ request, onClose }: { request: AskedRequest; onClose: () => void }) {
  const t = useTranslations("personalRequests");
  const commentId = useId();
  const [text, setText] = useState(() => request.budget.toLocaleString("en-US"));
  const [once, setOnce] = useState(request.once);
  const [comment, setComment] = useState("");
  const least = leastOf(request.now, once);
  const typed = amountOf(text, { least, most: null });
  const answer = useAnswerRequest(request.id, (given) => {
    toast.success(t(`done_${given}`));
    onClose();
  });
  const more = comment.trim() ? { comment: comment.trim() } : {};
  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (typed.amount !== null) answer.mutate({ answer: "approve", budget: typed.amount, once, ...more });
  }
  return (
    <form onSubmit={submit} noValidate className="space-y-4">
      <AmountInput label={t("givenBudget")} text={text} typed={typed} least={least} most={null} onType={setText} />
      <OnceOrForGood once={once} hint={t(once ? "onceHint" : "forGoodHintAdmin")} onChange={setOnce} />
      <div className="space-y-1.5">
        <Label htmlFor={commentId}>{t("comment")}</Label>
        <textarea id={commentId} rows={2} maxLength={2000} value={comment} onChange={(e) => setComment(e.target.value)} placeholder={t("commentPlaceholder")} className={TEXTAREA} />
      </div>
      {answer.error && (
        <p role="alert" className="text-sm break-keep text-destructive">
          {answer.error.message}
        </p>
      )}
      <DialogFooter>
        <Button type="button" variant="destructive" disabled={answer.isPending} onClick={() => answer.mutate({ answer: "reject", ...more })}>
          {t("reject")}
        </Button>
        <Button type="submit" disabled={typed.amount === null || answer.isPending || changedPeriod(request) !== null}>
          {answer.isPending && <Loader2 className="size-4 animate-spin" />}
          {t("approve")}
        </Button>
      </DialogFooter>
    </form>
  );
}

function Answered({ request }: { request: PersonalRequest }) {
  const t = useTranslations("personalRequests");
  const day = useDay();
  return (
    <dl className={FACTS}>
      <dt>{t("status")}</dt>
      <dd>
        <RequestStatusBadge status={request.status} />
      </dd>
      {request.approved && (
        <>
          <dt>{t("given")}</dt>
          <dd>
            <Wanted of={request.approved} />
          </dd>
        </>
      )}
      {request.reviewed_by && (
        <>
          <dt>{t("reviewedBy")}</dt>
          <dd>
            {request.reviewed_by}
            {request.reviewed_at && <span className="text-muted-foreground"> · {day(request.reviewed_at)}</span>}
          </dd>
        </>
      )}
      {request.comment && (
        <>
          <dt>{t("comment")}</dt>
          <dd className="wrap-anywhere whitespace-pre-wrap">{request.comment}</dd>
        </>
      )}
    </dl>
  );
}

const FACTS = "grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-2 text-sm [&_dt]:text-muted-foreground";

function RequestDialog({ request, onClose }: { request: AskedRequest; onClose: () => void }) {
  const t = useTranslations("personalRequests");
  const tp = useTranslations("peopleLimits");
  const day = useDay();
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] grid-cols-[minmax(0,1fr)] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="break-all">{nameOf(request)}</DialogTitle>
          <DialogDescription>
            <WhoIsIt person={request} />
          </DialogDescription>
        </DialogHeader>
        <dl className={FACTS}>
          {request.status === "pending" && (
            <>
              <dt>{t("now")}</dt>
              <dd className="space-y-0.5 tabular-nums">
                <Now request={request} />
                {request.now?.source && (
                  <Note>
                    {tp("origin")}: <Origin of={request.now} />
                  </Note>
                )}
              </dd>
            </>
          )}
          <dt>{t("wanted")}</dt>
          <dd>
            <Wanted of={request} />
          </dd>
          <dt>{t("askedAt")}</dt>
          <dd>{day(request.created_at)}</dd>
          <dt>{t("reason")}</dt>
          <dd className="wrap-anywhere whitespace-pre-wrap">{request.message}</dd>
        </dl>
        {request.status === "pending" ? (
          <>
            <InTheWay request={request} />
            <AnswerForm request={request} onClose={onClose} />
          </>
        ) : (
          <Answered request={request} />
        )}
        <Earlier id={request.id} />
      </DialogContent>
    </Dialog>
  );
}

// ─── Several at once ──────────────────────────────────────────

function ManyDialog({ answer, requests, onClose }: { answer: Answer; requests: AskedRequest[]; onClose: (answered: boolean) => void }) {
  const t = useTranslations("personalRequests");
  const ta = useTranslations("adminRequests");
  const tc = useTranslations("common");
  const commentId = useId();
  const run = useAnswerMany();
  // The list below the dialog changes while they are answered.
  const [chosen] = useState(requests);
  const [comment, setComment] = useState("");
  const [progress, setProgress] = useState<BulkProgress | null>(null);
  const [results, setResults] = useState<BulkItemResult[] | null>(null);
  const failed = results?.filter((x) => !x.ok) ?? [];
  const busy = progress !== null && !results;
  const close = () => !busy && onClose(results !== null);
  async function start() {
    setProgress({ total: chosen.length, done: 0, results: [] });
    setResults(await run(answer, chosen.map((x) => x.id), comment.trim(), setProgress));
  }
  return (
    <Dialog open onOpenChange={(open) => !open && close()}>
      <DialogContent className="max-h-[90vh] grid-cols-[minmax(0,1fr)] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{ta("bulkConfirmTitle", { action: t(answer), count: chosen.length })}</DialogTitle>
          <DialogDescription className="break-keep">{results ? "" : t(`many_${answer}`)}</DialogDescription>
        </DialogHeader>
        {results ? (
          <div className="space-y-2 text-sm">
            <p>{ta("bulkSucceeded", { count: results.length - failed.length })}</p>
            {failed.length > 0 && (
              <>
                <p className="font-medium text-destructive">{ta("bulkFailedTitle", { count: failed.length })}</p>
                <ul className="max-h-60 divide-y overflow-y-auto rounded-md border">
                  {failed.map((x) => (
                    <li key={x.id} className="px-3 py-2">
                      <p className="font-medium break-all">{nameOf(chosen.find((request) => request.id === x.id)!)}</p>
                      <p className="text-xs break-keep text-destructive">{x.error}</p>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
        ) : (
          <>
            <ul className="max-h-60 divide-y overflow-y-auto rounded-md border text-sm">
              {chosen.map((x) => (
                <li key={x.id} className="flex flex-wrap justify-between gap-x-3 px-3 py-2">
                  <span className="break-all">{nameOf(x)}</span>
                  <Wanted of={x} />
                </li>
              ))}
            </ul>
            <div className="space-y-1.5">
              <Label htmlFor={commentId}>{t("comment")}</Label>
              <textarea id={commentId} rows={2} maxLength={2000} disabled={busy} value={comment} onChange={(e) => setComment(e.target.value)} placeholder={t("commentPlaceholder")} className={TEXTAREA} />
            </div>
            {progress && (
              <p role="status" className="text-sm text-muted-foreground tabular-nums">
                {ta("bulkProgress", { done: progress.done, total: progress.total, failed: progress.results.filter((x) => !x.ok).length })}
              </p>
            )}
          </>
        )}
        <DialogFooter>
          {results ? (
            <Button type="button" onClick={close}>
              {ta("bulkClose")}
            </Button>
          ) : (
            <>
              <Button type="button" variant="outline" disabled={busy} onClick={close}>
                {tc("cancel")}
              </Button>
              <Button type="button" variant={answer === "reject" ? "destructive" : "default"} disabled={busy} onClick={start}>
                {busy && <Loader2 className="size-4 animate-spin" />}
                {t(answer)}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ─── The list ─────────────────────────────────────────────────

function Row({ request, checked, onCheck, onOpen }: { request: AskedRequest; checked: boolean; onCheck: (checked: boolean) => void; onOpen: () => void }) {
  const t = useTranslations("personalRequests");
  const day = useDay();
  const waits = request.status === "pending";
  const name = nameOf(request);
  return (
    <TableRow data-testid="personal-request" className="max-sm:relative max-sm:block max-sm:py-2">
      <TableCell className="w-8 align-top max-sm:inline-block max-sm:py-1">{waits && <input type="checkbox" className="size-4 cursor-pointer" aria-label={t("choose", { name })} checked={checked} onChange={(e) => onCheck(e.target.checked)} />}</TableCell>
      <TableCell className="align-top whitespace-normal max-sm:inline-block max-sm:py-1 max-sm:pr-20">
        <span className="font-medium break-all">{name}</span>
        {request.name && <span className="block text-xs text-muted-foreground">{request.user_id}</span>}
      </TableCell>
      <Cell name={t("now")}>
        <Now request={request} />
      </Cell>
      <Cell name={t("wanted")} className="sm:text-left">
        <Wanted of={request} />
        {request.approved && (request.approved.budget !== request.budget || request.approved.once !== request.once) && (
          <Note>
            {t("given")}: <Wanted of={request.approved} />
          </Note>
        )}
      </Cell>
      <Cell name={t("reason")} className="sm:max-w-60 sm:text-left">
        <p className="line-clamp-2 wrap-anywhere text-muted-foreground">{request.message}</p>
      </Cell>
      <Cell name={t("status")} className="sm:text-left">
        <RequestStatusBadge status={request.status} />
      </Cell>
      <Cell name={t("askedAt")} className="whitespace-nowrap sm:text-left">
        {day(request.created_at)}
      </Cell>
      <TableCell className="text-right align-top max-sm:absolute max-sm:top-2 max-sm:right-0">
        <Button type="button" size="sm" variant="outline" aria-label={t(waits ? "reviewOf" : "showOf", { name })} onClick={onOpen}>
          {t(waits ? "review" : "show")}
        </Button>
      </TableCell>
    </TableRow>
  );
}

/** `tabs` choose between the kinds of requests. */
export function PersonalBudgetRequests({ tabs }: { tabs: React.ReactNode }) {
  const t = useTranslations("personalRequests");
  const ta = useTranslations("adminRequests");
  const asked = requestsAsked(new URLSearchParams(useSearchParams().toString()));
  function ask(change: Partial<RequestsAsked>, replace = false) {
    const address = `?${withRequestsAsked(window.location.search, change)}`;
    if (replace) window.history.replaceState(null, "", address);
    else window.history.pushState(null, "", address);
  }
  const [open, setOpen] = useState<AskedRequest | null>(null);
  const [chosen, setChosen] = useState<Map<string, AskedRequest>>(new Map());
  const [many, setMany] = useState<Answer | null>(null);
  const query = usePersonalRequests(asked, PAGE);
  const { total = 0, items = [] } = query.data ?? {};
  const loading = query.isPending || query.isPlaceholderData;
  const pages = Math.max(1, Math.ceil(total / PAGE));
  const beyond = !loading && !query.isError && asked.page > pages;
  useEffect(() => {
    // The last ones of the last page are answered.
    if (beyond) ask({ page: pages }, true);
  }, [beyond, pages]);
  const waiting = items.filter((x) => x.status === "pending");
  const chosenHere = waiting.filter((x) => chosen.has(x.id)).length;
  function choose(requests: AskedRequest[], on: boolean) {
    const next = new Map(chosen);
    for (const x of requests) {
      if (on) next.set(x.id, x);
      else next.delete(x.id);
    }
    setChosen(next);
  }
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <SearchPeople value={asked.search} onSearch={(search) => ask({ search }, true)} />
        {tabs}
        <FormSelect aria-label={t("status")} value={asked.status || "all"} className="w-36" onValueChange={(x) => ask({ status: STATUSES.find((status) => status === x) ?? "" })}>
          <FormSelectItem value="all">{t("everyStatus")}</FormSelectItem>
          {STATUSES.map((status) => (
            <FormSelectItem key={status} value={status}>
              {t(`status_${status}`)}
            </FormSelectItem>
          ))}
        </FormSelect>
        {loading && !query.isError && <Loader2 aria-label={t("loading")} className="size-4 animate-spin text-muted-foreground" />}
        <span className="ml-auto text-sm text-muted-foreground tabular-nums">{query.data && !loading && t("count", { count: total })}</span>
      </div>
      {chosen.size > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/40 px-4 py-2">
          <span className="mr-auto text-sm font-medium">{ta("bulkSelectedCount", { count: chosen.size })}</span>
          <Button type="button" size="sm" onClick={() => setMany("approve")}>
            {ta("bulkApprove")}
          </Button>
          <Button type="button" size="sm" variant="destructive" onClick={() => setMany("reject")}>
            {ta("bulkReject")}
          </Button>
          <Button type="button" size="sm" variant="ghost" onClick={() => setChosen(new Map())}>
            {ta("clearSelection")}
          </Button>
        </div>
      )}
      {query.isError && (
        <p role="alert" className="text-sm text-destructive">
          {ta("loadError")} {query.error.message}
        </p>
      )}
      {items.length > 0 && (
        <div className={cn("rounded-lg border", loading && "opacity-60")} aria-busy={loading}>
          <Table className="max-sm:block">
            <TableHeader className="max-sm:hidden">
              <TableRow>
                <TableHead className="w-8">
                  {waiting.length > 0 && (
                    <input
                      type="checkbox"
                      className="size-4 cursor-pointer"
                      aria-label={ta("selectAll")}
                      checked={chosenHere === waiting.length}
                      ref={(el) => {
                        if (el) el.indeterminate = chosenHere > 0 && chosenHere < waiting.length;
                      }}
                      onChange={(e) => choose(waiting, e.target.checked)}
                    />
                  )}
                </TableHead>
                <TableHead>{t("person")}</TableHead>
                <TableHead className="text-right">{t("now")}</TableHead>
                <TableHead>{t("wanted")}</TableHead>
                <TableHead>{t("reason")}</TableHead>
                <TableHead>{t("status")}</TableHead>
                <TableHead>{t("askedAt")}</TableHead>
                <TableHead className="w-16" />
              </TableRow>
            </TableHeader>
            <TableBody className="max-sm:block">
              {items.map((x) => (
                <Row key={x.id} request={x} checked={chosen.has(x.id)} onCheck={(on) => choose([x], on)} onOpen={() => setOpen(x)} />
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      {query.data && !items.length && !beyond && <p className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">{t(asked.search ? "noneFound" : asked.status === "pending" ? "noneWaiting" : "none")}</p>}
      <Pager page={asked.page} size={PAGE} total={total} onPage={(page) => ask({ page })} />
      {open && (
        <RequestDialog
          key={open.id}
          request={items.find((x) => x.id === open.id) ?? open}
          onClose={() => {
            // What was answered alone is not to be answered again with the others.
            choose([open], false);
            setOpen(null);
          }}
        />
      )}
      {many && (
        <ManyDialog
          answer={many}
          requests={[...chosen.values()]}
          onClose={(answered) => {
            if (answered) setChosen(new Map());
            setMany(null);
          }}
        />
      )}
    </div>
  );
}

// ─── What may be asked for ────────────────────────────────────

/** Whether people may ask, and for how much at most. */
export function PersonalRequestSettings() {
  const t = useTranslations("personalRequests");
  const tc = useTranslations("common");
  const labelId = useId();
  const mostId = useId();
  const query = usePortalSettings();
  const update = useUpdatePortalSettings();
  const [typed, setTyped] = useState<string | null>(null);
  if (query.isError)
    return (
      <p role="alert" className="text-sm text-destructive">
        {query.error.message}
      </p>
    );
  if (!query.data) return null;
  const { personal_budget_requests_enabled: enabled, personal_budget_request_max: most } = query.data;
  const text = typed ?? most?.toLocaleString("en-US") ?? "";
  const amount = parseMoney(text);
  const bad = amount === undefined || amount === 0;
  const onError = (e: Error) => toast.error(e.message);
  function save(e: React.FormEvent) {
    e.preventDefault();
    if (bad || amount === most) return;
    update.mutate(
      { personal_budget_request_max: amount },
      {
        onSuccess: () => {
          setTyped(null);
          toast.success(t("settingsSaved"));
        },
        onError,
      },
    );
  }
  return (
    <Card data-testid="personal-request-settings">
      <CardContent className="space-y-4">
        <div className="flex items-start justify-between gap-4">
          <div className="space-y-1">
            <h3 id={labelId} className="text-base leading-6 font-semibold">
              {t("mayAsk")}
            </h3>
            <p className="text-sm break-keep text-muted-foreground">{t(enabled ? "mayAskHint" : "mayNotAskHint")}</p>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={enabled}
            aria-labelledby={labelId}
            disabled={update.isPending}
            className="mt-0.5 inline-flex h-6 w-11 shrink-0 items-center rounded-full bg-input px-0.5 transition-colors focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none disabled:opacity-50 aria-checked:bg-primary"
            onClick={() => update.mutate({ personal_budget_requests_enabled: !enabled }, { onSuccess: () => toast.success(t("settingsSaved")), onError })}
          >
            <span className={cn("size-5 rounded-full bg-background shadow-sm transition-transform", enabled && "translate-x-5")} />
          </button>
        </div>
        {enabled && (
          <form onSubmit={save} noValidate className="space-y-1.5">
            <Label htmlFor={mostId}>{t("most")}</Label>
            <div className="flex items-center gap-2">
              <div className="relative w-40">
                <span aria-hidden className="absolute top-1/2 left-3 -translate-y-1/2 text-sm text-muted-foreground">
                  $
                </span>
                <Input id={mostId} inputMode="decimal" autoComplete="off" className="pl-7 text-right tabular-nums" aria-invalid={bad || undefined} aria-describedby={`${mostId}-hint`} placeholder={t("noMost")} value={text} onChange={(e) => setTyped(e.target.value)} />
              </div>
              <Button type="submit" variant="outline" disabled={bad || amount === most || update.isPending}>
                {tc("save")}
              </Button>
            </div>
            <p id={`${mostId}-hint`} className={cn("text-xs break-keep", bad ? "text-destructive" : "text-muted-foreground")}>
              {bad ? t("amount_number") : t("mostHint")}
            </p>
          </form>
        )}
      </CardContent>
    </Card>
  );
}
