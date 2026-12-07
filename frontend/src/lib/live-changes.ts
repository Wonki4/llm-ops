import type { LiveChangeDiff } from "@/types";

export type LiveChangeKind = "image" | "command" | "changed" | "added" | "removed" | "others";

export interface LiveChangeRow {
  kind: LiveChangeKind;
  /** `image`, `command`, `others`, or the flag as typed (`--max-num-seqs`). */
  label: string;
  portal: string;
  cluster: string;
}

/** One flag as it reads on a command line: every occurrence, a bare flag for a null value. */
export function flagText(key: string, values: (string | null)[]): string {
  return values.map((value) => (value === null ? `--${key}` : `--${key} ${value}`)).join(" ");
}

const words = (tokens: string[] | null | undefined) => (tokens ?? []).join(" ");
const sorted = <T,>(group: Record<string, T> | undefined) =>
  Object.entries(group ?? {}).sort(([a], [b]) => a.localeCompare(b));

/** The rows of one pool's change table: image, command, changed, added, removed, loose arguments. */
export function diffRows(diff: LiveChangeDiff): LiveChangeRow[] {
  const rows: LiveChangeRow[] = [];
  if (diff.image) {
    rows.push({ kind: "image", label: "image", portal: diff.image.portal ?? "", cluster: diff.image.cluster ?? "" });
  }
  if (diff.command) {
    rows.push({ kind: "command", label: "command", portal: words(diff.command.portal), cluster: words(diff.command.cluster) });
  }
  for (const [key, sides] of sorted(diff.changed)) {
    rows.push({ kind: "changed", label: `--${key}`, portal: flagText(key, sides.portal), cluster: flagText(key, sides.cluster) });
  }
  for (const [key, values] of sorted(diff.added)) {
    rows.push({ kind: "added", label: `--${key}`, portal: "", cluster: flagText(key, values) });
  }
  for (const [key, values] of sorted(diff.removed)) {
    rows.push({ kind: "removed", label: `--${key}`, portal: flagText(key, values), cluster: "" });
  }
  if (diff.others) {
    rows.push({ kind: "others", label: "others", portal: words(diff.others.portal), cluster: words(diff.others.cluster) });
  }
  return rows;
}
