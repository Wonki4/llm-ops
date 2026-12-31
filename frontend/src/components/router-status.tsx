import { NamedStateBadge } from "@/components/state-badge";
import { routerTone, type Tone } from "@/lib/state-tone";
import { cn } from "@/lib/utils";

const TEXT: Partial<Record<Tone, string>> = {
  bad: "text-destructive",
  attention: "text-amber-800 dark:text-amber-300",
};

export function HealthBadge({ status }: { status: string }) {
  return <NamedStateBadge kind="health" state={status} />;
}

export function SyncBadge({ status }: { status: string }) {
  return <NamedStateBadge kind="sync" state={status} />;
}

/** What Argo CD says about a router. */
export function RouterMessage({ health, sync, children, className }: { health?: string; sync?: string; children: string; className?: string }) {
  return <p className={cn("wrap-anywhere", TEXT[routerTone(health, sync)] ?? "text-muted-foreground", className)}>{children}</p>;
}
