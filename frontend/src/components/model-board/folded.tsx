"use client";

// One line each for what needs no look: with the groups above they add up to all models and all GPUs.

import { useState, type ReactNode } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { ChevronRight } from "lucide-react";

import { COLUMNS, Flow, type Shown } from "@/components/model-board/flow";
import { usePoolName } from "@/components/model-board/words";
import { Button } from "@/components/ui/button";
import { modelPath } from "@/lib/input-rules";
import { alone, sum, type Board, type Group, type Unit } from "@/lib/model-board";
import { cn } from "@/lib/utils";

const SOME = 20;

/** `open`: something in it is open or searched for. After that the reader decides. */
function Row({ title, middle, units = [], open, children }: { title: string; middle?: string; units?: Unit[]; open: boolean; children: ReactNode }) {
  const t = useTranslations("modelBoard");
  const [chosen, choose] = useState<{ open: boolean; when: boolean } | null>(null);
  const shown = chosen?.when === open ? chosen.open : open;
  const gpus = units.reduce((all, unit) => all + sum(unit.gpus), 0);
  const known = units.filter((unit) => unit.ready !== null && unit.desired !== null);
  const pods = known.length > 0 && t("pods", { ready: known.reduce((all, unit) => all + unit.ready!, 0), desired: known.reduce((all, unit) => all + unit.desired!, 0) });
  return (
    <section className="rounded-xl border bg-card">
      <h2>
        <button type="button" aria-expanded={shown} onClick={() => choose({ open: !shown, when: open })}
          className={cn("w-full items-center rounded-xl px-4 py-3 text-left text-sm hover:bg-muted/50", COLUMNS, "gap-y-0.5")}>
          <span className="flex items-center gap-2 font-medium @4xl:col-span-2"><ChevronRight className={cn("size-4 shrink-0", shown && "rotate-90")} />{title}</span>
          <span className="pl-6 tabular-nums text-muted-foreground @4xl:pl-0">{middle ?? pods}</span>
          {gpus > 0 && <span className="pl-6 tabular-nums text-muted-foreground @4xl:pl-0">{t("gpuCount", { count: gpus })}</span>}
        </button>
      </h2>
      {shown && <div className="border-t px-4">{children}</div>}
    </section>
  );
}

/** A long list, a part at a time. `at` is always in it. */
function Some<T>({ items, at = -1, children }: { items: T[]; at?: number; children: (item: T) => ReactNode }) {
  const t = useTranslations("modelBoard");
  const [limit, setLimit] = useState(SOME);
  const shown = Math.max(limit, at + 1);
  return (
    <>
      <ul className="divide-y">{items.slice(0, shown).map(children)}</ul>
      {items.length > shown && (
        <div className="border-t py-2"><Button variant="ghost" size="sm" onClick={() => setLimit(shown + 5 * SOME)}>{t("more", { count: items.length - shown })}</Button></div>
      )}
    </>
  );
}

export function Folded({ folded, ...shown }: { folded: Board["folded"] } & Shown) {
  const t = useTranslations("modelBoard");
  const poolName = usePoolName();
  const { single, cloud, unknown, unlinked, others } = folded;
  const searched = !!shown.term.trim();
  const groups = (list: Group[]) => {
    const at = list.findIndex((group) => group.id === shown.opened?.group);
    return { open: searched || at >= 0, children: <Some items={list} at={at}>{(group) => <li key={group.id} className="py-2"><Flow group={group} {...shown} /></li>}</Some> };
  };
  const cloudModels = cloud.reduce((all, of) => all + of.models.length, 0);
  return (
    <>
      {single.length > 0 && <Row title={t("folded.single", { count: single.length })} units={single.flatMap((group) => group.units)} {...groups(single)} />}
      {cloudModels > 0 && (
        <Row title={t("folded.cloud", { count: cloudModels })} middle={cloud.map(({ provider, models }) => `${provider} ${models.length}`).join(", ")} open={searched}>
          <dl className="space-y-3 py-3 text-sm">
            {cloud.map(({ provider, models }) => (
              <div key={provider}><dt className="text-xs text-muted-foreground">{provider}</dt>
                <dd className="flex flex-wrap gap-x-4 gap-y-1">{models.map((name) => <Link key={name} className="wrap-anywhere hover:underline" href={modelPath(name, "connections")}>{name}</Link>)}</dd></div>
            ))}
          </dl>
        </Row>
      )}
      {unknown.length > 0 && (
        <Row title={t("folded.unknown", { count: unknown.length })} open={searched}>
          <Some items={unknown}>
            {({ name, addresses }) => (
              <li key={name} className="flex flex-wrap items-baseline justify-between gap-x-6 py-2 text-sm">
                <Link className="wrap-anywhere hover:underline" href={modelPath(name, "connections")}>{name}</Link>
                <span className="text-xs wrap-anywhere text-muted-foreground">{addresses.join(", ")}</span>
              </li>
            )}
          </Some>
        </Row>
      )}
      {unlinked.length > 0 && <Row title={t("folded.unlinked", { count: unlinked.length })} units={unlinked} {...groups(unlinked.map(alone))} />}
      {others.length > 0 && (
        <Row title={t("folded.others", { count: others.length })} middle="" units={others} open={searched}>
          <Some items={others}>
            {(unit) => (
              <li key={unit.id} className="flex flex-wrap items-baseline justify-between gap-x-6 py-2 text-sm">
                <span className="min-w-0 wrap-anywhere"><span className="text-muted-foreground">{unit.ns} / </span>{unit.name}</span>
                <span className="tabular-nums text-muted-foreground">
                  {shown.board.pools.filter((pool) => unit.gpus[pool.id]).map((pool) => `${poolName(pool)} ${t("count", { count: unit.gpus[pool.id] })}`).join(", ")}
                </span>
              </li>
            )}
          </Some>
        </Row>
      )}
    </>
  );
}
