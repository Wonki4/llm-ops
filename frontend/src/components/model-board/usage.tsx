"use client";

// How much the GPUs really do. What is not known has no place on the board, and is never a 0.

import { useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { ChevronRight } from "lucide-react";

import { FOCUS, Some, usePoolName, useTime } from "@/components/model-board/words";
import { busy, uncounted, type Board, type Busy, type Numbers, type Opened, type Unit, type UsageSource } from "@/lib/model-board";
import { cn } from "@/lib/utils";

const ENOUGH = 0.9; // of the GPUs: with less it is told how many are known

export const percent = (of: number) => Math.round(of * 100);
const short = (of: number) => (of < 10 ? Math.round(of * 10) / 10 : Math.round(of));

/** "사용률 62%", and of how many GPUs that is the average. */
export function useUtil() {
  const t = useTranslations("modelBoard.usage");
  return ({ util, known, held }: ReturnType<typeof busy>) => util === null ? null
    : `${t("util", { value: percent(util) })}${known < held * ENOUGH ? `, ${t("average", { count: known })}` : ""}`;
}

export const sourceOf = (board: Board, cluster: string) => board.usage?.find((source) => source.cluster_id === cluster);

/** Under the pods of a deployment. */
export function UnitNumbers({ unit }: { unit: Unit }) {
  const t = useTranslations("modelBoard.usage");
  const { kv, rpm, waiting } = unit.usage?.now ?? { kv: null, rpm: null, waiting: null };
  const lines = [
    [kv !== null && t("kv", { value: percent(kv) }), rpm !== null && t("rpm", { value: short(rpm) })].filter(Boolean).join(", "),
    waiting !== null && waiting >= 0.5 && t("waiting", { value: Math.round(waiting) }),
  ];
  return lines.map((line, at) => line && <span key={at} className="w-full text-xs tabular-nums text-muted-foreground">{line}</span>);
}

/** The table of a deployment, or why there is none. */
export function UnitUsage({ unit, board }: { unit: Unit; board: Board }) {
  const t = useTranslations("modelBoard.usage");
  const source = sourceOf(board, unit.cluster_id);
  const { usage } = unit;
  if (!source || unit.service || unit.gone || source.state === "late" || source.state === "settings") return null; // the last two are told at the top
  if (source.state === "none" || !usage) return (
    <p className="text-sm text-muted-foreground">
      {t(source.state === "none" ? "notConnected" : "noNumbers")}
      {source.state === "none" && unit.cluster !== null && <> <Link className="underline" href="/admin/infrastructure?tab=clusters">{t("clusters")}</Link></>}
    </p>
  );
  return (
    <div className="flex flex-wrap gap-x-10 gap-y-4">
      {usage.parts.map((part, at) => <Highs key={at} part={part} days={source.days!} unit={unit} board={board} />)}
    </div>
  );
}

function Highs({ part, days, unit, board }: { part: NonNullable<Unit["usage"]>["parts"][number]; days: number; unit: Unit; board: Board }) {
  const t = useTranslations("modelBoard.usage");
  const poolName = usePoolName();
  const pools = board.pools.filter((pool) => part.pools[pool.id]);
  const share = (of: number | null) => of !== null && `${percent(of)}%`;
  const number = (of: number | null) => of !== null && t("number", { value: short(of) });
  const gpus = (id: string, { now, known, high }: Busy) => {
    const all = busy([unit], id);
    const some = now !== null && all.known < all.held * ENOUGH && <span className="block text-xs text-muted-foreground">{t("average", { count: known })}</span>;
    return [<>{share(now)}{some}</>, share(high), now ?? high] as const;
  };
  const ofEngine = (kind: keyof Numbers, says: typeof share) => [says(part.now[kind]), says(part.high[kind]), part.now[kind] ?? part.high[kind]] as const;
  const rows = [
    ...pools.map((pool) => [pools.length > 1 ? `${t("gpus")}, ${poolName(pool)}` : t("gpus"), ...gpus(pool.id, part.pools[pool.id])] as const),
    [t("fullest"), ...ofEngine("kv", share)] as const,
    [t("running"), ...ofEngine("running", number)] as const,
    [t("queued"), ...ofEngine("waiting", number)] as const,
    ["RPM", ...ofEngine("rpm", number)] as const,
  ].filter(([, , , known]) => known !== null);
  const role = part.role && <p className="text-sm font-medium">{part.role === "prefill" ? "Prefill" : "Decode"}</p>;
  if (!rows.length) return <div className="space-y-1">{role}<p className="text-sm text-muted-foreground">{t("noNumbers")}</p></div>;
  return (
    <div className="space-y-1">
      {role}
      <table className="text-sm">
        <thead>
          <tr className="text-xs text-muted-foreground">
            <td />
            {[t("now"), t("highest", { days })].map((title) => <th key={title} scope="col" className="py-1 pl-6 text-right font-normal">{title}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map(([name, now, high]) => (
            <tr key={name} className="border-t align-top">
              <th scope="row" className="py-1 text-left font-normal text-muted-foreground">{name}</th>
              {[now, high].map((value, at) => <td key={at} className="py-1 pl-6 text-right tabular-nums">{value || <span className="text-muted-foreground">{t("unknown")}</span>}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Clusters whose numbers could not be read for a while. The rest of the board is as new as ever. */
export function UsageNotices({ sources }: { sources: UsageSource[] }) {
  const t = useTranslations("modelBoard");
  const time = useTime();
  return sources.map(({ cluster_id, name, state, seen_at, error }) => {
    const of = { name: name ?? t("portalCluster") };
    if (state === "settings") return <p key={cluster_id}>{t("usage.settings", of)} <Link className="underline" href="/admin/infrastructure?tab=clusters">{t("usage.clusters")}</Link></p>;
    return <p key={cluster_id}>{seen_at ? t("usage.lateSince", { ...of, time: time(seen_at) }) : t("usage.neverRead", of)}{error && <span className="text-muted-foreground"> ({error})</span>}</p>;
  });
}

/**
 * One line, because it is nothing urgent. Whoever looks for GPUs opens it. The number is not that of all clusters if of some
 * nobody knows, so these are named, also when the number is 0.
 */
export function HardlyUsed({ board, searched, opened, onShow }: { board: Board; searched: boolean; opened: Opened | null; onShow: (opened: Opened) => void }) {
  const t = useTranslations("modelBoard");
  const poolName = usePoolName();
  const [open, setOpen] = useState(false);
  const pools = Object.fromEntries(board.pools.map((pool) => [pool.id, pool]));
  const { idle } = board;
  if (!idle) return null;
  const without = uncounted(board);
  const counted = board.pools.some((pool) => without.every((cluster) => cluster.id !== pool.cluster_id));
  if (!idle.length && (searched || !without.length || !counted)) return null;
  const title = (
    <span className="flex min-w-0 flex-wrap items-baseline gap-x-3">
      {t("usage.idle", { count: idle.reduce((all, line) => all + line.gpus, 0) })}
      {without.length > 0 && <span className="min-w-0 text-xs font-normal wrap-anywhere text-muted-foreground">{t("usage.uncounted", { names: without.map(({ name }) => name ?? t("portalCluster")).join(", ") })}</span>}
    </span>
  );
  if (!idle.length) return <p className="rounded-lg border bg-card px-4 py-3 text-sm font-medium">{title}</p>;
  return (
    <section className="rounded-lg border bg-card">
      <h2>
        <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className={cn("flex w-full items-center gap-2 rounded-lg px-4 py-3 text-left text-sm font-medium hover:bg-muted/50", FOCUS)}>
          <ChevronRight className={cn("size-4 shrink-0", open && "rotate-90")} />{title}
        </button>
      </h2>
      {open && (
        <div className="border-t px-2">
          <Some items={idle}>
            {({ unit, group, name, ns, pool, gpus, util, rpm, note }) => {
              const highs = [util !== null && t("usage.util", { value: percent(util) }), rpm !== null && t("usage.rpm", { value: short(rpm) })].filter(Boolean).join(", ");
              const text = (
                <>
                  <span className="min-w-0 wrap-anywhere">{!group && <span className="text-muted-foreground">{ns} / </span>}<span className="font-medium">{name}</span>
                    {note && <span className="block text-xs text-muted-foreground">{t(`usage.note.${note}`)}</span>}</span>
                  <span className="min-w-0 wrap-anywhere">{poolName(pools[pool])} <span className="tabular-nums">{t("count", { count: gpus })}</span></span>
                  <span className="tabular-nums text-muted-foreground">{highs && t("usage.highs", { values: highs })}</span>
                </>
              );
              const look = "grid w-full items-baseline gap-x-6 rounded-md px-2 py-2 text-left text-sm @2xl:grid-cols-3";
              const item = `unit:${unit}`, isOpen = opened?.item === item;
              return (
                <li key={`${unit} ${pool}`}>
                  {group
                    ? <button type="button" aria-current={isOpen || undefined} className={cn(look, FOCUS, isOpen ? "bg-muted" : "hover:bg-muted/60")} onClick={() => onShow({ item, group })}>{text}</button>
                    : <div className={look}>{text}</div>}
                </li>
              );
            }}
          </Some>
        </div>
      )}
    </section>
  );
}
