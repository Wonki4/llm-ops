"use client";

import { useEffect, useState, type RefObject } from "react";
import type { Line } from "@/lib/model-board";

const between = (path: Set<string>, line: Line) => line.a.some((item) => path.has(item)) && line.b.some((item) => path.has(item));

/** The lines between the cells of a group, drawn behind them from where the cells are. */
export function Lines({ box, lines, path }: { box: RefObject<HTMLDivElement | null>; lines: Line[]; path: Set<string> | null }) {
  const [drawn, setDrawn] = useState<string[]>([]);

  useEffect(() => {
    const root = box.current;
    if (!root) return;
    const cells = new Map([...root.querySelectorAll<HTMLElement>("[data-cell]")].map((cell) => [cell.dataset.cell, cell]));
    const measure = () => {
      const from = root.getBoundingClientRect();
      setDrawn(lines.map((line) => {
        const [a, b] = [line.from, line.to].map((key) => cells.get(key)?.getBoundingClientRect());
        if (!a || !b) return "";
        const [x1, y1, x2, y2] = [a.right - from.left, a.top + a.height / 2 - from.top, b.left - from.left, b.top + b.height / 2 - from.top];
        const bend = (x2 - x1) / 2;
        return `M${x1} ${y1}C${x1 + bend} ${y1} ${x2 - bend} ${y2} ${x2} ${y2}`;
      }));
    };
    const observer = new ResizeObserver(measure);
    for (const cell of [root, ...cells.values()]) observer.observe(cell);
    return () => observer.disconnect();
  }, [box, lines]);

  return (
    <svg className="pointer-events-none absolute inset-0 hidden size-full fill-none @4xl:block" aria-hidden>
      {lines.map((line, at) => {
        const strong = path && between(path, line);
        return drawn[at] && (
          <path key={`${line.from} ${line.to}`} d={drawn[at]} strokeWidth={strong ? 2 : 1.25}
            className={strong ? "stroke-foreground" : path ? "stroke-border" : "stroke-muted-foreground/50"} />
        );
      })}
    </svg>
  );
}
