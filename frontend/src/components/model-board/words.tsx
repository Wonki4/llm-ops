"use client";

// What the parts of the board say in the same way.

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { TriangleAlert } from "lucide-react";

import { Button } from "@/components/ui/button";
import { parseServerDate, useLocaleTag } from "@/lib/locale";
import type { Board, Pool, Problem, Unit } from "@/lib/model-board";

const SOME = 20;

export function useTime() {
  const tag = useLocaleTag();
  return (at: string) => {
    const date = parseServerDate(at);
    const today = date.toDateString() === new Date().toDateString();
    return date.toLocaleString(tag, { ...(today ? {} : { month: "numeric", day: "numeric" }), hour: "2-digit", minute: "2-digit" });
  };
}

export function usePoolName() {
  const t = useTranslations("modelBoard");
  return ({ cluster, type, resource }: Pool) =>
    `${cluster ?? t("portalCluster")} / ${type ?? t("unknownType")}${resource === "nvidia.com/gpu" ? "" : ` (${resource.replace(/^.*\//, "")})`}`;
}

export function useProblemText() {
  const t = useTranslations("modelBoard.problem");
  return ({ kind, count, target, via }: Problem) => (kind === "missing_model" ? t(`missing_${via!}`, { target: target! }) : t(kind, { count, target: target ?? "" }));
}

export function ProblemLine({ problem }: { problem: Problem }) {
  const text = useProblemText();
  return (
    <span className="flex items-start gap-1 text-xs text-destructive">
      <TriangleAlert className="mt-0.5 size-3 shrink-0" aria-hidden />
      <span className="min-w-0 wrap-anywhere">{text(problem)}</span>
    </span>
  );
}

/** How many pods can answer, of how many there should be. */
export function Pods({ unit, board }: { unit: Unit; board: Board }) {
  const t = useTranslations("modelBoard");
  const time = useTime();
  const seen = unit.late && board.late.find((source) => source.source === unit.cluster_id)?.seen_at;
  const count = unit.gone ? t("gone")
    : unit.ready === null ? t(unit.service ? "noDeployment" : "podsUnknown")
    : unit.desired === null ? t("podsReady", { ready: unit.ready })
    : t("pods", { ready: unit.ready, desired: unit.desired });
  return <span className="text-xs tabular-nums text-muted-foreground">{count}{seen && ` · ${t("asOf", { time: time(seen) })}`}</span>;
}

/** A long list, a part at a time. `at` is always in it. */
export function Some<T>({ items, at = -1, children }: { items: T[]; at?: number; children: (item: T) => ReactNode }) {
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
