import type { ComponentProps } from "react";
import { useTranslations } from "next-intl";

import { Badge } from "@/components/ui/badge";
import { TONE_STYLES, toneOf, type StateKind, type Tone } from "@/lib/state-tone";
import { cn } from "@/lib/utils";

type Look = Omit<ComponentProps<typeof Badge>, "variant">;

/** A pale badge in the color of its meaning. */
export function ToneBadge({ tone, className, ...props }: Look & { tone: Tone }) {
  return <Badge data-tone={tone} className={cn(TONE_STYLES[tone], className)} {...props} />;
}

/** A state whose word the caller has; the color comes from what it is the state of. */
export function StateBadge({ kind, state, ...props }: Look & { kind: StateKind; state: string }) {
  return <ToneBadge tone={toneOf(kind, state)} {...props} />;
}

type Named = "deployment" | "health" | "sync" | "check" | "membership";

/** The words for the states of Kubernetes and Argo CD; one without a word keeps the name it has there. */
export function useStateName(of: Named) {
  const t = useTranslations(`states.${of}`);
  return (state: string) => (state && t.has(state) ? t(state) : state);
}

/** The original name stays on hover: it is the one to search for or to compare with `kubectl`. */
export function NamedStateBadge({ kind, state, ...props }: Look & { kind: Exclude<Named, "membership">; state: string }) {
  const name = useStateName(kind)(state);
  return <StateBadge kind={kind} state={state} title={name === state ? undefined : state} {...props}>{name}</StateBadge>;
}

/** The state of a deployment, of one of its pools or of a serving found in the cluster. */
export function DeploymentStatusBadge({ status, className }: { status: string; className?: string }) {
  return <NamedStateBadge kind="deployment" state={status} className={className} />;
}

export function BenchmarkStatusBadge({ status }: { status: string }) {
  const t = useTranslations("benchmarkStatus");
  return <StateBadge kind="benchmark" state={status}>{t.has(status) ? t(status) : status}</StateBadge>;
}
