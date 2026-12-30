"use client";

import { useDeferredValue, useMemo, useState } from "react";
import { usePathname, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { Search } from "lucide-react";

import { COLUMNS, Flow } from "@/components/model-board/flow";
import { Details } from "@/components/model-board/details";
import { Folded } from "@/components/model-board/folded";
import { HardlyUsed, UsageNotices, useUtil } from "@/components/model-board/usage";
import { ProblemLine, usePoolName, useTime } from "@/components/model-board/words";
import { Button } from "@/components/ui/button";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import {
  busy, everyUnit, narrowed, openedBy, problemsBy, withOpened,
  type Board, type Late, type Opened, type Pool, type Problem, type UsageSource,
} from "@/lib/model-board";
import { cn } from "@/lib/utils";

const FIRST_PROBLEMS = 5;

export function ModelBoard({ board }: { board: Board }) {
  const t = useTranslations("modelBoard");
  const time = useTime();
  const params = useSearchParams();
  const pathname = usePathname();
  const [search, setSearch] = useState("");
  const term = useDeferredValue(search);
  const cluster = params.get("cluster") ?? "";
  const shown = useMemo(() => narrowed(board, term, cluster), [board, term, cluster]);
  const problems = useMemo(() => problemsBy(board.problems), [board]);
  const used = useMemo(() => {
    const units = everyUnit(board);
    return Object.fromEntries(board.pools.map((pool) => [pool.id, busy(units, pool.id)]));
  }, [board]);
  const unread = board.usage?.filter(({ state }) => state === "late" || state === "settings") ?? [];
  // Groups stay whole, so they may lead to a cluster that is not chosen.
  const whole = { ...shown, pools: board.pools };
  const opened = openedBy(params, whole);

  // The address changes without a word to the server: everything is here already.
  const go = (next: URLSearchParams) => window.history.replaceState(null, "", `${pathname}?${next}`);
  const now = () => new URLSearchParams(params.toString());
  const onOpen = (next: Opened) => {
    const same = opened?.item === next.item && (opened.group === next.group || !next.item.startsWith("pool:"));
    const to = withOpened(now(), same ? null : next);
    if (!same && !openedBy(to, whole)) { // the map also leads to what is searched away
      to.delete("cluster");
      setSearch("");
    }
    go(to);
  };
  const choose = (id: string) => {
    const next = withOpened(now(), null);
    next.delete("ns");
    if (id) next.set("cluster", id);
    else next.delete("cluster");
    go(next);
  };

  const flow = { board, problems, term, opened, onOpen };
  const nothing = !shown.groups.length && Object.values(shown.folded).every((of) => !of.length);
  return (
    <div className="@container space-y-5">
      {board.late.length + unread.length > 0 && <Sources late={board.late} unread={unread} />}
      {shown.pools.length > 0 && (
        <div className="space-y-3">
          <ul className="grid gap-3 @xl:grid-cols-2 @5xl:grid-cols-3">
            {shown.pools.map((pool) => <li key={pool.id}><Bar pool={pool} used={used[pool.id]} open={!!opened && !opened.group && opened.item === `pool:${pool.id}`} onOpen={onOpen} /></li>)}
          </ul>
          {opened && !opened.group && <Details key={opened.item} item={opened.item} group={null} board={board} onOpen={onOpen} />}
        </div>
      )}
      {shown.problems.length > 0 && <Attention problems={shown.problems} opened={opened} onOpen={onOpen} />}
      {!!shown.idle?.length && <HardlyUsed idle={shown.idle} board={board} opened={opened} onOpen={onOpen} />}
      {(!nothing || shown !== board) && <div className="flex flex-wrap items-center gap-3">
        <label className="relative min-w-0 grow basis-60 @2xl:max-w-sm"><Search className="absolute left-3 top-2.5 size-4 text-muted-foreground" aria-hidden />
          <Input type="search" className="pl-9" aria-label={t("search")} placeholder={t("search")} value={search} onChange={(event) => setSearch(event.target.value)} />
        </label>
        {board.clusters.length > 1 && (
          <FormSelect aria-label={t("cluster")} className="w-48" value={board.clusters.some((one) => one.id === cluster) ? cluster : ""} placeholder={t("allClusters")} onValueChange={choose}>
            <FormSelectItem value="">{t("allClusters")}</FormSelectItem>
            {board.clusters.map(({ id, name }) => <FormSelectItem key={id} value={id}>{name ?? t("portalCluster")}</FormSelectItem>)}
          </FormSelect>
        )}
        {board.read_at && <p className="ml-auto text-xs text-muted-foreground">{t("readAt", { time: time(board.read_at) })}</p>}
      </div>}
      {nothing ? (board.read_at || shown !== board) && <p className="text-sm text-muted-foreground">{t(shown === board ? "empty" : "nothingFound")}</p> : (
        <div className="space-y-3">
          {shown.groups.length > 0 && (
            <div className={cn(COLUMNS, "hidden px-4 text-xs text-muted-foreground @4xl:grid")} aria-hidden>
              {(["called", "models", "units", "gpus"] as const).map((column) => <span key={column}>{t(column)}</span>)}
            </div>
          )}
          {shown.groups.map((group) => <section key={group.id} aria-label={group.id} className="rounded-xl border bg-card p-4"><Flow group={group} {...flow} /></section>)}
          <Folded folded={shown.folded} {...flow} />
        </div>
      )}
    </div>
  );
}

/** Clusters, or LiteLLM, that could not be read for a while. */
function Sources({ late, unread }: { late: Late[]; unread: UsageSource[] }) {
  const t = useTranslations("modelBoard");
  const time = useTime();
  const first = late.filter((source) => !source.seen_at && !source.error);
  return (
    <div role="status" className="space-y-1 rounded-lg border bg-muted/40 px-4 py-3 text-sm">
      {first.length > 0 && <p>{t("firstReading")}</p>}
      {late.filter((source) => !first.includes(source)).map(({ source, name, seen_at, error }) => {
        const of = { name: source === "litellm" ? "LiteLLM" : (name ?? t("portalCluster")) };
        return <p key={source}>{seen_at ? t("lateSince", { ...of, time: time(seen_at) }) : t("neverRead", of)}{error && <span className="text-muted-foreground"> ({error})</span>}</p>;
      })}
      <UsageNotices sources={unread} />
    </div>
  );
}

/** Of all GPUs those that are assigned, and of these as much darker as they really do. */
function Bar({ pool, used: { util, known, held }, open, onOpen }: { pool: Pool; used: ReturnType<typeof busy>; open: boolean; onOpen: (opened: Opened) => void }) {
  const t = useTranslations("modelBoard");
  const poolName = usePoolName();
  const says = useUtil()({ util, known, held });
  const { used, total } = pool;
  return (
    <button type="button" aria-expanded={open} onClick={() => onOpen({ item: `pool:${pool.id}`, group: null })}
      className={cn("w-full space-y-2 rounded-lg border bg-card px-4 py-3 text-left text-sm hover:border-foreground/40", open && "border-foreground", pool.late && "opacity-60")}>
      <span className="flex flex-wrap items-baseline justify-between gap-x-3">
        <span className="min-w-0 font-medium wrap-anywhere">{poolName(pool)}</span>
        <span className="tabular-nums">{total === null ? t("gpuCount", { count: used }) : `${used}/${total}`}{says && `, ${says}`}</span>
      </span>
      {total !== null && total > 0 && (
        <span className="block h-2 overflow-hidden rounded-full bg-muted-foreground/20" aria-hidden>
          <span className={cn("block h-full overflow-hidden rounded-full", util === null ? "bg-foreground/70" : "bg-foreground/35")} style={{ width: `${Math.min(100, (used / total) * 100)}%` }}>
            {util !== null && <span className="block h-full bg-foreground/90" style={{ width: `${util * 100}%` }} />}
          </span>
        </span>
      )}
      {pool.partial && <span className="block text-xs text-muted-foreground">{t("partial")}</span>}
    </button>
  );
}

function Attention({ problems, opened, onOpen }: { problems: Problem[]; opened: Opened | null; onOpen: (opened: Opened) => void }) {
  const t = useTranslations("modelBoard");
  const [all, setAll] = useState(false);
  const shown = all ? problems : problems.slice(0, FIRST_PROBLEMS);
  return (
    <section className="rounded-lg border bg-card">
      <h2 className="px-4 pt-3 text-sm font-medium">{t("attention")} <span className="tabular-nums">{problems.length}</span></h2>
      <ul className="p-2">
        {shown.map((problem, at) => {
          const { item, group, name, more } = problem;
          const text = (
            <>
              <span className="min-w-0 text-sm font-medium wrap-anywhere">{name ?? t("everyModel")}{more > 0 && <span className="font-normal text-muted-foreground"> {t("more", { count: more })}</span>}</span>
              <ProblemLine problem={problem} />
            </>
          );
          const look = "grid w-full items-baseline gap-x-6 rounded-md px-2 py-1.5 text-left @2xl:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]";
          return (
            <li key={at}>
              {item && group
                ? <button type="button" className={cn(look, "hover:bg-muted/60")} onClick={() => opened?.item !== item && onOpen({ item, group })}>{text}</button>
                : <div className={look}>{text}</div>}
            </li>
          );
        })}
      </ul>
      {shown.length < problems.length && <div className="border-t p-2"><Button variant="ghost" size="sm" onClick={() => setAll(true)}>{t("more", { count: problems.length - shown.length })}</Button></div>}
    </section>
  );
}
