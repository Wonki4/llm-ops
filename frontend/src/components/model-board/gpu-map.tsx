"use client";

// Who holds the GPUs of one type in one cluster. A place is as large as the number of GPUs in it. Where there is no room
// for that, it is a list.

import { useState, type CSSProperties } from "react";
import { useTranslations } from "next-intl";

import { Note } from "@/components/subject-limits";
import { usePoolName } from "@/components/model-board/words";
import { areas, tilesOf, waitingFor, type Board, type Group, type Opened, type Pool, type Tile } from "@/lib/model-board";
import { cn } from "@/lib/utils";

export function GpuMap({ board, pool, group, onOpen }: { board: Board; pool: Pool; group: Group | null; onOpen: (opened: Opened) => void }) {
  const t = useTranslations("modelBoard");
  const poolName = usePoolName();
  const [listed, setListed] = useState<string | null>(null);
  const tiles = tilesOf(board, pool);
  const waiting = waitingFor(board, pool);
  const list = tiles.find((tile) => tile.key === listed);
  const mine = new Set(group?.units.map((unit) => unit.id));

  const text = (tile: Tile) => {
    if (tile.unit) return tile.unit.name;
    return tile.key === "more" ? t("more", { count: tile.units!.length }) : t(`map.${tile.key as "others" | "unusable" | "free"}`);
  };
  const open = (tile: Tile) => {
    if (tile.units) return () => setListed(listed === tile.key ? null : tile.key);
    const to = tile.unit;
    return to && (() => onOpen({ item: `unit:${to.id}`, group: null }));
  };

  return (
    <div className="space-y-3">
      <p className="pr-8 text-sm font-medium">{poolName(pool)} <span className="font-normal tabular-nums text-muted-foreground">{t("gpuCount", { count: pool.total ?? pool.used })}</span></p>
      {pool.partial && <Note>{t("partial")}</Note>}
      <ul className="space-y-1 @2xl:relative @2xl:h-64 @2xl:space-y-0">
        {areas(tiles, 3).map(({ x, y, w, h, ...tile }) => {
          const onClick = open(tile);
          const Tag = onClick ? "button" : "div";
          const most = tile.key === "free" && pool.most_free !== null && t("map.most", { count: pool.most_free });
          const says = [text(tile), t("gpuCount", { count: tile.gpus }), most].filter(Boolean).join(", ");
          return (
            <li key={tile.key} style={{ "--x": `${x}%`, "--y": `${y}%`, "--w": `${w}%`, "--h": `${h}%` } as CSSProperties}
              className="@2xl:absolute @2xl:top-(--y) @2xl:left-(--x) @2xl:h-(--h) @2xl:w-(--w) @2xl:p-0.5">
              <Tag {...(onClick && { type: "button", onClick, "aria-label": says, "aria-expanded": tile.units ? listed === tile.key : undefined })} title={says}
                className={cn("flex size-full flex-wrap justify-between gap-x-3 overflow-hidden rounded-md border p-2 text-left text-xs leading-tight @2xl:flex-col @2xl:flex-nowrap @2xl:justify-start",
                  !tile.unit && !tile.units ? "border-dashed text-muted-foreground"
                    : tile.unit && mine.has(tile.unit.id) ? "border-2 border-primary bg-primary/15"
                    : "bg-muted hover:border-foreground/40")}>
                <span className="font-medium wrap-anywhere">{text(tile)}</span>
                <span className="tabular-nums">{t("count", { count: tile.gpus })}</span>
                {most && <span className="w-full">{most}</span>}
              </Tag>
            </li>
          );
        })}
      </ul>
      {list?.units && (
        <ul className="divide-y rounded-lg border bg-background text-sm">
          {list.units.map((unit) => (
            <li key={unit.id} className="flex items-baseline justify-between gap-3 px-3 py-1.5">
              <span className="min-w-0 wrap-anywhere"><span className="text-muted-foreground">{unit.ns} / </span>{unit.name}</span>
              <span className="shrink-0 tabular-nums">{t("count", { count: unit.gpus[pool.id] })}</span>
            </li>
          ))}
        </ul>
      )}
      {waiting.length > 0 && (
        <ul className="space-y-0.5 text-sm">
          {waiting.map(({ unit, pods }) => <li key={unit.id} className="wrap-anywhere">{t("map.waiting", { name: unit.name, gpus: unit.per_pod, count: pods })}</li>)}
        </ul>
      )}
    </div>
  );
}
