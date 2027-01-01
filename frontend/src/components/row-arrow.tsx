import { ChevronRight } from "lucide-react";
import { useTranslations } from "next-intl";
import { cn } from "@/lib/utils";

/**
 * The arrow of a table row that opens. The row takes the mouse, but the keyboard and a screen reader
 * reach only a button. It has no handler of its own: a press goes on to the row, which opens.
 */
export function RowArrow({ open, name, className }: { open: boolean; name: string; className?: string }) {
  const t = useTranslations("common");
  const label = t("details", { name });
  return (
    <button type="button" aria-expanded={open} aria-label={label} title={label}
      // As high as a line of text, so that a row does not grow around it.
      className={cn("-my-1 inline-flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none", className)}>
      <ChevronRight className={cn("size-4 transition-transform", open && "rotate-90")} />
    </button>
  );
}
