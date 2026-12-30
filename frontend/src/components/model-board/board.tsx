"use client";

import { useDeferredValue, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { usePathname, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { ChevronDown, Search } from "lucide-react";

import { COLUMNS, Flow, type Shown } from "@/components/model-board/flow";
import { Details, DETAILS } from "@/components/model-board/details";
import { Folded } from "@/components/model-board/folded";
import { HardlyUsed, UsageNotices, useUtil } from "@/components/model-board/usage";
import { FOCUS, ProblemLine, usePoolName, useTime } from "@/components/model-board/words";
import { Button } from "@/components/ui/button";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import {
  busy, everyUnit, groupName, narrowed, openedBy, problemsBy, troublesOf, withOpened,
  type Board, type Late, type Opened, type Pool, type Trouble, type UsageSource,
} from "@/lib/model-board";
import { cn } from "@/lib/utils";

const FIRST_TROUBLES = 5;
const FIRST_NAMES = 3;

/** What was pressed. `away`: not a cell of its own, but a row or a place on the map that leads to one. */
type Pressed = { from: Element | null; away: boolean };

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
  const troubles = useMemo(() => troublesOf(shown), [shown]);
  const used = useMemo(() => {
    const units = everyUnit(board);
    return Object.fromEntries(board.pools.map((pool) => [pool.id, busy(units, pool.id)]));
  }, [board]);
  const unread = board.usage?.filter(({ state }) => state === "late" || state === "settings") ?? [];
  // Groups stay whole, so they may lead to a cluster that is not chosen.
  const whole = { ...shown, pools: board.pools };
  const opened = openedBy(params, whole);
  const root = useRef<HTMLDivElement>(null);
  const opener = useRef<Element | null>(null); // where the focus goes back to
  const pressed = useRef<Pressed | null>(null); // until what it opens is on the screen
  const moved = useRef(false);

  /** Brings the cell that is open into view, above its details. Only for a list or the map the focus goes there as well. */
  const arrive = (by: Pressed | null) => {
    const details = document.getElementById(DETAILS);
    if (!details) return false;
    const cells = [...root.current!.querySelectorAll('[data-cell][aria-expanded="true"]')]; // of a model one in each rule
    (cells.find((cell) => cell === by?.from) ?? cells[0] ?? details).scrollIntoView({ block: "nearest" });
    if (by?.away) details.focus({ preventScroll: true });
    opener.current = by?.from ?? null;
    return true;
  };
  // Only a new address moves the page. The details may also come back after a search, or in another place with the next reading.
  const address = `${params.get("open")} ${params.get("in")}`;
  useEffect(() => { moved.current = true; }, [address]);
  useEffect(() => {
    if (!moved.current || (!arrive(pressed.current) && term !== search)) return; // a group that was searched away comes a little later
    moved.current = false;
    pressed.current = null;
  });

  // The address changes without a word to the server: everything is here already. The way back leads through what was open.
  const go = (next: URLSearchParams, how: "pushState" | "replaceState" = "pushState") => window.history[how](null, "", `${pathname}?${next}`);
  const now = () => new URLSearchParams(params.toString());
  const isOpen = (next: Opened) => opened?.item === next.item && (opened.group === next.group || !next.item.startsWith("pool:"));
  const open = (next: Opened, by: Pressed) => {
    if (isOpen(next)) return arrive(by);
    pressed.current = by;
    const to = withOpened(now(), next);
    if (!openedBy(to, whole)) { // the map also leads to what is searched away
      to.delete("cluster");
      setSearch("");
    }
    go(to);
  };
  const onShow = (next: Opened) => open(next, { from: document.activeElement, away: true });
  const onClose = (scroll: boolean) => {
    const from = opener.current;
    const back = from?.isConnected && from !== document.body ? from : root.current?.querySelector('[data-cell][aria-expanded="true"]');
    go(withOpened(now(), null));
    if (back instanceof HTMLElement) back.focus({ preventScroll: !scroll });
  };
  const onOpen = (next: Opened, from: Element) => {
    if (isOpen(next)) go(withOpened(now(), null));
    else open(next, { from, away: false });
  };
  const onKeyDown = (event: KeyboardEvent) => {
    // A search field and an open list have an Esc of their own.
    if (event.key === "Escape" && opened && !event.defaultPrevented && !(event.target instanceof HTMLInputElement)) onClose(true);
  };
  const choose = (id: string) => {
    const next = withOpened(now(), null);
    next.delete("ns");
    if (id) next.set("cluster", id);
    else next.delete("cluster");
    go(next, "replaceState");
  };

  const flow = { board, problems, term, opened, onOpen, onShow, onClose };
  const nothing = !shown.groups.length && Object.values(shown.folded).every((of) => !of.length);
  return (
    <div ref={root} onKeyDown={onKeyDown} className="@container space-y-5 [&_button:enabled]:cursor-pointer">
      {board.late.length + unread.length > 0 && <Sources late={board.late} unread={unread} />}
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
      {shown.pools.length > 0 && (
        <div className="space-y-3">
          <ul className="grid gap-3 @xl:grid-cols-2 @5xl:grid-cols-3">
            {shown.pools.map((pool) => <li key={pool.id}><Bar pool={pool} used={used[pool.id]} open={!!opened && !opened.group && opened.item === `pool:${pool.id}`} onOpen={onOpen} /></li>)}
          </ul>
          {shown.pools.some((pool) => pool.total) && <Shades util={shown.pools.some((pool) => used[pool.id].util !== null)} />}
          {opened && !opened.group && <Details key={opened.item} item={opened.item} group={null} board={board} onShow={onShow} onClose={onClose} />}
        </div>
      )}
      {troubles.length > 0 && <Attention troubles={troubles} opened={opened} onShow={onShow} />}
      <HardlyUsed board={shown} searched={!!term.trim()} opened={opened} onShow={onShow} />
      {nothing ? (board.read_at || shown !== board) && <p className="text-sm text-muted-foreground">{t(shown === board ? "empty" : "nothingFound")}</p> : (
        <div className="space-y-3">
          {shown.groups.length > 0 && (
            <div className={cn(COLUMNS, "hidden px-4 text-xs text-muted-foreground @4xl:grid")} aria-hidden>
              {(["called", "models", "units", "gpus"] as const).map((column) => <span key={column}>{t(column)}</span>)}
            </div>
          )}
          {shown.groups.map((group) => <section key={group.id} aria-label={groupName(group)} className="rounded-xl border bg-card p-4"><Flow group={group} {...flow} /></section>)}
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

const SHADES = { used: "bg-foreground/90", assigned: "bg-foreground/35", rest: "bg-muted-foreground/20" };

/** What the shades of the bars mean. The numbers beside each bar say the same in words. */
function Shades({ util }: { util: boolean }) {
  const t = useTranslations("modelBoard.bar");
  return (
    <p className="flex flex-wrap gap-x-4 gap-y-1 px-1 text-xs text-muted-foreground" aria-hidden>
      {(["used", "assigned", "rest"] as const).filter((shade) => util || shade !== "used").map((shade) => (
        <span key={shade} className="inline-flex items-center gap-1.5"><span className={cn("h-2 w-4 rounded-full", SHADES[shade])} />{t(shade)}</span>
      ))}
    </p>
  );
}

/** Of all GPUs those that are assigned, and of these as much darker as they really do, if that is known. */
function Bar({ pool, used: { util, known, held }, open, onOpen }: { pool: Pool; used: ReturnType<typeof busy>; open: boolean; onOpen: Shown["onOpen"] }) {
  const t = useTranslations("modelBoard");
  const poolName = usePoolName();
  const says = useUtil()({ util, known, held });
  const { used, total } = pool;
  return (
    <button type="button" data-cell={`bar:${pool.id}`} aria-expanded={open} aria-controls={open ? DETAILS : undefined}
      onClick={(event) => onOpen({ item: `pool:${pool.id}`, group: null }, event.currentTarget)}
      className={cn("w-full scroll-mt-6 scroll-mb-(--below) space-y-2 rounded-lg border bg-card px-4 py-3 text-left text-sm hover:border-foreground/40 hover:bg-muted/50", FOCUS, open && "border-foreground", pool.late && "text-muted-foreground")}>
      <span className="flex items-start gap-2">
        <span className="flex min-w-0 grow flex-wrap items-baseline justify-between gap-x-3">
          <span className="min-w-0 font-medium wrap-anywhere">{poolName(pool)}</span>
          <span className="tabular-nums">{t("assigned", { count: total === null ? `${used}` : `${used}/${total}` })}{says && `, ${says}`}</span>
        </span>
        <ChevronDown className={cn("mt-0.5 size-4 shrink-0 text-muted-foreground", open && "rotate-180")} />
      </span>
      {total !== null && total > 0 && (
        <span className={cn("block h-2 overflow-hidden rounded-full", SHADES.rest, pool.late && "opacity-60")} aria-hidden>
          <span className={cn("block h-full overflow-hidden rounded-full", SHADES.assigned)} style={{ width: `${Math.min(100, (used / total) * 100)}%` }}>
            {util !== null && <span className={cn("block h-full", SHADES.used)} style={{ width: `${util * 100}%` }} />}
          </span>
        </span>
      )}
      {pool.partial && <span className="block text-xs text-muted-foreground">{t("partial")}</span>}
    </button>
  );
}

const ROW = "grid gap-x-6 @2xl:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)_minmax(0,1fr)] @4xl:grid-cols-[minmax(0,14rem)_minmax(0,26rem)_minmax(0,1fr)]";

/** The worst first, and beside each what is wrong and which names suffer from it. */
function Attention({ troubles, opened, onShow }: { troubles: Trouble[]; opened: Opened | null; onShow: (opened: Opened) => void }) {
  const t = useTranslations("modelBoard");
  const [all, setAll] = useState(false);
  const shown = all ? troubles : troubles.slice(0, FIRST_TROUBLES);
  return (
    <section className="rounded-lg border bg-card">
      <div className={cn(ROW, "items-baseline px-4 pt-3")}>
        <h2 className="text-sm font-medium">{t("attention")} <span className="tabular-nums">{troubles.length}</span></h2>
        <p className="col-start-3 hidden text-xs text-muted-foreground @2xl:block" aria-hidden>{t("suffering")}</p>
      </div>
      <ul className="p-2">
        {shown.map(({ key, item, group, name, more, clusters, names, problems }) => {
          const text = (
            <>
              <span className="flex min-w-0 flex-wrap items-baseline gap-x-2 text-sm">
                <span className="min-w-0 font-medium wrap-anywhere">{name ?? t("everyModel")}</span>
                {more > 0 && <span className="text-muted-foreground">{t("more", { count: more })}</span>}
                {clusters.length > 0 && <span className="min-w-0 text-xs wrap-anywhere text-muted-foreground">{clusters.map((cluster) => cluster ?? t("portalCluster")).join(", ")}</span>}
              </span>
              <span className="min-w-0 space-y-0.5">{problems.map((problem, n) => <ProblemLine key={n} problem={problem} />)}</span>
              {names.length > 0 && (
                <span className="min-w-0 text-xs wrap-anywhere">
                  <span className="text-muted-foreground @2xl:sr-only">{t("suffering")} </span>
                  {names.slice(0, FIRST_NAMES).join(", ")}{names.length > FIRST_NAMES && ` ${t("more", { count: names.length - FIRST_NAMES })}`}
                </span>
              )}
            </>
          );
          const look = cn(ROW, "w-full items-baseline gap-y-0.5 rounded-md px-2 py-1.5 text-left");
          const isOpen = !!opened && (opened.item === item || problems.some((problem) => problem.item === opened.item));
          return (
            <li key={key}>
              {item && group
                ? <button type="button" aria-current={isOpen || undefined} className={cn(look, FOCUS, isOpen ? "bg-muted" : "hover:bg-muted/60")} onClick={() => onShow({ item, group })}>{text}</button>
                : <div className={look}>{text}</div>}
            </li>
          );
        })}
      </ul>
      {troubles.length > FIRST_TROUBLES && (
        <div className="border-t p-2"><Button variant="ghost" size="sm" aria-expanded={all} onClick={() => setAll(!all)}>{all ? t("fold") : t("more", { count: troubles.length - shown.length })}</Button></div>
      )}
    </section>
  );
}
