"use client";

// Who counts TPM and RPM of personal keys. As long as LiteLLM does, it holds back a model that is outside the total too.

import { useEffect, useRef, useState } from "react";
import { Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import Link from "next/link";
import { toast } from "sonner";

import { Pager } from "@/components/subject-limits";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { useCountPersonalKeys, usePersonalKeyRates } from "@/hooks/use-subject-limits";
import { stepsOf, type OtherKey, type PersonalKeyRates as Rates } from "@/lib/personal-key-rates";

const ID = "personal-key-rates"; // the tables of budgets and limits link to it
const PAGE = 10;

const shown = (value: number | null) => value?.toLocaleString() ?? "-";

/** Asks once more: requests that do not pass the gateway have no other limit. */
function Confirm({ rates, empty, onClose }: { rates: Rates; empty: boolean; onClose: () => void }) {
  const t = useTranslations("personalKeyRates");
  const tc = useTranslations("common");
  const count = useCountPersonalKeys((onlyGateway) => {
    toast.success(t(onlyGateway ? "emptied" : "filled"));
    onClose();
  });
  return (
    <Dialog open onOpenChange={(open) => !open && !count.isPending && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t(empty ? "emptyTitle" : "fillTitle")}</DialogTitle>
          <DialogDescription className="break-keep">
            {t(empty ? "emptyWhat" : "fillWhat", { count: empty ? rates.same : rates.emptied })} {t("soon")}
          </DialogDescription>
        </DialogHeader>
        {empty && (
          <div className="space-y-3 text-sm break-keep">
            <p>{t("emptyHolds", { tpm: shown(rates.default.tpm), rpm: shown(rates.default.rpm) })}</p>
            <p className="rounded-md border border-amber-600/40 bg-amber-50 p-3 text-amber-800 dark:bg-amber-950/30 dark:text-amber-300">{t("emptyWarning")}</p>
          </div>
        )}
        {count.isError && (
          <p role="alert" className="text-sm text-destructive">
            {count.error.message}
          </p>
        )}
        <DialogFooter>
          <Button type="button" variant="outline" disabled={count.isPending} onClick={onClose}>
            {tc("cancel")}
          </Button>
          <Button type="button" disabled={count.isPending} onClick={() => count.mutate(empty)}>
            {count.isPending && <Loader2 className="size-4 animate-spin" />}
            {t(empty ? "empty" : "fill")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function OtherKeys({ items }: { items: OtherKey[] }) {
  return (
    <ul className="divide-y rounded-lg border text-sm">
      {items.map((item, i) => (
        <li key={i}>
          <Link href={`/admin/users/${encodeURIComponent(item.user_id)}?tab=keys`} className="flex flex-wrap items-center gap-x-6 gap-y-1 px-3 py-2.5 hover:bg-muted/50">
            <span className="min-w-0 flex-1 max-sm:basis-full">
              <span className="block font-medium break-all">{item.name || item.user_id}</span>
              <span className="block text-xs break-all text-muted-foreground">{[item.name && item.user_id, item.key_alias].filter(Boolean).join(" · ")}</span>
            </span>
            {(["tpm", "rpm"] as const).map(
              (of) =>
                item[of] !== null && (
                  <span key={of} className="tabular-nums">
                    <span className="text-xs text-muted-foreground">{of.toUpperCase()}</span> {shown(item[of])}
                  </span>
                ),
            )}
          </Link>
        </li>
      ))}
    </ul>
  );
}

export function PersonalKeyRates() {
  const t = useTranslations("personalKeyRates");
  const [page, setPage] = useState(1);
  const [listed, setListed] = useState(false);
  const [asked, setAsked] = useState<"empty" | "fill" | null>(null);
  const query = usePersonalKeyRates(page, PAGE);
  const rates = query.data;
  const card = useRef<HTMLDivElement>(null);
  const loaded = !!rates;
  useEffect(() => {
    // The browser looked for the place before it was there.
    if (loaded && window.location.hash === `#${ID}`) card.current?.scrollIntoView({ block: "center" });
  }, [loaded]);

  if (query.isError && !rates)
    return (
      <p role="alert" className="text-sm text-destructive">
        {query.error.message}
      </p>
    );
  if (!rates) return null;
  const { only_gateway: alone, same, other, emptied } = rates;
  const steps = stepsOf(rates);
  const values = { tpm: shown(rates.tpm), rpm: shown(rates.rpm) };
  return (
    <Card id={ID} ref={card} data-testid={ID}>
      <CardContent className="space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 flex-1 basis-72 space-y-1 text-sm break-keep text-muted-foreground">
            <h3 className="text-base leading-6 font-semibold text-foreground">{t("title")}</h3>
            <p>
              {alone ? t("alone") : same ? t("both", { ...values, count: same }) : t("bothNew", values)}{" "}
              {other > 0 && (
                <>
                  {t(alone ? "othersHeld" : "othersStay", { count: other })}{" "}
                  <button type="button" aria-expanded={listed} className="text-primary hover:underline" onClick={() => setListed(!listed)}>
                    {t(listed ? "hide" : "show")}
                  </button>
                </>
              )}
            </p>
            {alone && same > 0 && <p className="text-amber-700 dark:text-amber-400">{t("left", { count: same })}</p>}
            {!alone && emptied > 0 && <p className="text-amber-700 dark:text-amber-400">{t("notFilled", { count: emptied })}</p>}
            {steps.missing && <p>{t("missing")}</p>}
          </div>
          <div className="flex shrink-0 flex-wrap gap-2">
            {steps.fill && (
              <Button type="button" size="sm" variant="outline" onClick={() => setAsked("fill")}>
                {t(alone ? "fill" : "fillRest")}
              </Button>
            )}
            {(steps.empty || steps.missing) && (
              <Button type="button" size="sm" variant="outline" disabled={steps.missing} onClick={() => setAsked("empty")}>
                {t(alone ? "emptyRest" : "empty")}
              </Button>
            )}
          </div>
        </div>
        {listed && other > 0 && (
          <>
            <OtherKeys items={rates.items} />
            <Pager page={page} size={PAGE} total={other} onPage={setPage} />
          </>
        )}
      </CardContent>
      {asked && <Confirm rates={rates} empty={asked === "empty"} onClose={() => setAsked(null)} />}
    </Card>
  );
}
