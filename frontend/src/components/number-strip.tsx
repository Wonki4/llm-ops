import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

export interface NumberCell {
  label: string;
  value: ReactNode;
  /** A second, smaller line. */
  note?: ReactNode;
  /** Only while the number is a problem. A red 0 is a false alarm. */
  tone?: "danger" | "warning" | false;
  /** Shown on hover. */
  title?: string;
}

const FOUR = "grid grid-cols-[repeat(2,minmax(min-content,1fr))] @2xl:grid-cols-[repeat(4,minmax(min-content,1fr))]";
const TONES = { danger: "text-destructive", warning: "text-amber-700 dark:text-amber-400" };

/**
 * Numbers to read, in one strip. A number that can be pressed is a box of its own instead, as in `PeopleCounts`.
 * Four cells stand two by two until there is room for all. Fewer stand side by side and wrap when a number does not fit.
 */
export function NumberStrip({ cells, testId }: { cells: NumberCell[]; testId?: string }) {
  return (
    <div className="@container" data-testid={testId}>
      <dl className={cn("gap-px overflow-hidden rounded-lg border bg-border bg-clip-padding", cells.length === 4 ? FOUR : "flex flex-wrap")}>
        {cells.map(({ label, value, note, tone, title }) => (
          <div key={label} title={title} className="min-w-fit flex-1 bg-card px-4 py-2">
            <dt className="text-sm text-muted-foreground">{label}</dt>
            <dd className={cn("flex min-h-7 flex-wrap items-center gap-x-3 text-xl leading-7 font-semibold tabular-nums", tone && TONES[tone])}>{value}</dd>
            {note && <dd className="text-xs text-muted-foreground tabular-nums">{note}</dd>}
          </div>
        ))}
      </dl>
    </div>
  );
}
