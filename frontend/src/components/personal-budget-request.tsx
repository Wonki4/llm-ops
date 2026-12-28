"use client";

// Someone asks for a larger budget of their personal keys. It is the one over all models.

import { useId, useState } from "react";
import { Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { usePeriodText } from "@/components/budget-period";
import { Note, OnceOrForGood } from "@/components/subject-limits";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useMe } from "@/hooks/use-api";
import { useAskForBudget, useCancelRequest, useMyPersonalRequests } from "@/hooks/use-personal-budget-requests";
import { money, type BudgetRow } from "@/lib/model-budgets";
import { amountOf, leastOf, waitingOf, type RequestStatus, type TypedAmount } from "@/lib/personal-budget-requests";

export const TEXTAREA =
  "w-full rounded-md border border-input bg-transparent px-3 py-2 text-sm shadow-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none";

const COLORS: Record<RequestStatus, string> = {
  pending: "bg-yellow-100 text-yellow-700 dark:bg-yellow-900/30 dark:text-yellow-400",
  approved: "bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400",
  rejected: "bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400",
  cancelled: "bg-muted text-muted-foreground",
  expired: "bg-muted text-muted-foreground",
};

export function RequestStatusBadge({ status }: { status: RequestStatus }) {
  const t = useTranslations("personalRequests");
  return <Badge className={COLORS[status]}>{t(`status_${status}`)}</Badge>;
}

/** "$20.00 · this period only" */
export function Wanted({ of }: { of: { budget: number; once: boolean } }) {
  const t = useTranslations("subjectLimits");
  return (
    <span className="tabular-nums">
      <span className="font-medium">{money(of.budget)}</span> <span className="whitespace-nowrap text-muted-foreground">· {t(of.once ? "once" : "forGood")}</span>
    </span>
  );
}

/** The new amount, with what is wrong with it below. `least` is what applies now. */
export function AmountInput({ label, text, typed, least, most, autoFocus, onType }: { label: string; text: string; typed: TypedAmount; least: number | null; most: number | null; autoFocus?: boolean; onType: (text: string) => void }) {
  const t = useTranslations("personalRequests");
  const id = useId();
  const { problem } = typed;
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      <div className="relative w-40">
        <span aria-hidden className="absolute top-1/2 left-3 -translate-y-1/2 text-sm text-muted-foreground">
          $
        </span>
        <Input id={id} inputMode="decimal" autoComplete="off" autoFocus={autoFocus} className="pl-7 text-right tabular-nums" aria-invalid={problem !== null || undefined} aria-describedby={`${id}-hint`} value={text} onChange={(e) => onType(e.target.value)} />
      </div>
      <div id={`${id}-hint`}>
        {problem ? (
          <p role="status" className="text-xs break-keep text-destructive">
            {t(`amount_${problem}`, { budget: money((problem === "tooMuch" ? most : least) ?? 0) })}
          </p>
        ) : (
          most !== null && <Note>{t("amount_tooMuch", { budget: money(most) })}</Note>
        )}
      </div>
    </div>
  );
}

function AskDialog({ total, most, onClose }: { total: BudgetRow; most: number | null; onClose: () => void }) {
  const t = useTranslations("personalRequests");
  const tb = useTranslations("modelBudgets");
  const tc = useTranslations("common");
  const text = usePeriodText();
  const reasonId = useId();
  const [amount, setAmount] = useState("");
  const [once, setOnce] = useState(true);
  const [message, setMessage] = useState("");
  const least = leastOf({ budget: total.budget, raised_until: total.raised_until ?? null }, once);
  const typed = amountOf(amount, { least, most });
  const ask = useAskForBudget(() => {
    toast.success(t("sent"));
    onClose();
  });
  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (typed.amount !== null && message.trim()) ask.mutate({ budget: typed.amount, once, message: message.trim() });
  }
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <form onSubmit={submit} noValidate className="space-y-4">
          <DialogHeader>
            <DialogTitle>{t("ask")}</DialogTitle>
            <DialogDescription className="break-keep">{t("askHint")}</DialogDescription>
          </DialogHeader>
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 rounded-md bg-muted p-3 text-sm tabular-nums [&_dd]:text-right [&_dt]:text-muted-foreground">
            <dt>{tb("spent")}</dt>
            <dd>{text.spent(total.spent ?? 0, total.window)}</dd>
            <dt>{t("now")}</dt>
            <dd>{text.budget(total.budget ?? 0, total.period)}</dd>
          </dl>
          <AmountInput label={t("wantedBudget")} text={amount} typed={typed} least={least} most={most} autoFocus onType={setAmount} />
          <OnceOrForGood once={once} hint={t(once ? "onceHint" : "forGoodHint")} onChange={setOnce} />
          <div className="space-y-1.5">
            <Label htmlFor={reasonId}>{t("reason")}</Label>
            <textarea id={reasonId} rows={3} maxLength={2000} required value={message} onChange={(e) => setMessage(e.target.value)} placeholder={t("reasonPlaceholder")} className={TEXTAREA} />
          </div>
          {ask.error && (
            <p role="alert" className="text-sm break-keep text-destructive">
              {ask.error.message}
            </p>
          )}
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" variant="outline" disabled={ask.isPending}>
                {tc("cancel")}
              </Button>
            </DialogClose>
            <Button type="submit" disabled={typed.amount === null || !message.trim() || ask.isPending}>
              {ask.isPending && <Loader2 className="size-4 animate-spin" />}
              {t("send")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Below the budgets: a button, or the request that waits. */
export function AskForBudget({ total }: { total: BudgetRow }) {
  const t = useTranslations("personalRequests");
  const tl = useTranslations("subjectLimits");
  const [open, setOpen] = useState(false);
  const me = useMe().data;
  const query = useMyPersonalRequests();
  const cancel = useCancelRequest(() => toast.success(t("cancelled")));
  if (!query.data) return null;
  const { enabled, max_budget: most, requests } = query.data;
  const waiting = waitingOf(requests);
  if (waiting)
    return (
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        <span>
          {t("asked", { budget: money(waiting.budget) })} <span className="text-muted-foreground">· {tl(waiting.once ? "once" : "forGood")}</span>
        </span>
        <Button type="button" variant="outline" size="sm" disabled={cancel.isPending} onClick={() => cancel.mutate(waiting.id, { onError: (e) => toast.error(e.message) })}>
          {t("cancel")}
        </Button>
      </div>
    );
  // The server takes requests only while the person may have personal keys.
  if (!enabled || !me?.personal_keys_enabled || total.budget === null) return null;
  if (most !== null && total.budget >= most) return <Note>{t("noMore", { budget: money(most) })}</Note>;
  return (
    <div>
      <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)}>
        {t("ask")}
      </Button>
      {open && <AskDialog total={total} most={most} onClose={() => setOpen(false)} />}
    </div>
  );
}
