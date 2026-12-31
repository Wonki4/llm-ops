import { Badge } from "@/components/ui/badge";
import { healthTone, routerTone, syncTone, type Tone } from "@/lib/router-status";
import { cn } from "@/lib/utils";

const VARIANT = { bad: "destructive", attention: "outline", good: "default", quiet: "secondary" } as const;
const ATTENTION = "border-amber-600/30 bg-amber-500/15 text-amber-800 dark:text-amber-300";
const TEXT: Record<Tone, string> = {
  bad: "text-destructive",
  attention: "text-amber-800 dark:text-amber-300",
  good: "text-muted-foreground",
  quiet: "text-muted-foreground",
};

function ToneBadge({ tone, label, status }: { tone: Tone; label?: string; status: string }) {
  return (
    <Badge variant={VARIANT[tone]} className={cn(tone === "attention" && ATTENTION)}>
      {label ? `${label}: ${status}` : status}
    </Badge>
  );
}

export function HealthBadge({ status, label }: { status: string; label?: string }) {
  return <ToneBadge tone={healthTone(status)} label={label} status={status} />;
}

export function SyncBadge({ status, label }: { status: string; label?: string }) {
  return <ToneBadge tone={syncTone(status)} label={label} status={status} />;
}

/** What Argo CD says about a router. */
export function RouterMessage({ health, sync, children, className }: { health?: string; sync?: string; children: string; className?: string }) {
  return <p className={cn("wrap-anywhere", TEXT[routerTone(health, sync)], className)}>{children}</p>;
}
