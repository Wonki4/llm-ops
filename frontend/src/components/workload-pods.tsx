"use client";

import { useQuery } from "@tanstack/react-query";
import { useTranslations } from "next-intl";

import { apiFetch } from "@/lib/api";
import { Badge } from "@/components/ui/badge";

export interface WorkloadPod {
  workload: string; name: string; status: string; ready: number; containers: number;
  restarts: number; node: string | null; started_at: string | null;
}

/** A portal deployment by id, or a discovered Deployment by its place in the cluster. */
export type PodTarget =
  | { id: string }
  | { cluster_id: string | null; namespace: string; deployment_name: string };

function podsUrl(target: PodTarget) {
  if ("id" in target) return `/api/model-deployments/${target.id}/pods`;
  const qs = new URLSearchParams({ namespace: target.namespace, deployment_name: target.deployment_name });
  if (target.cluster_id) qs.set("cluster_id", target.cluster_id);
  return `/api/model-deployments/external/pods?${qs}`;
}

function age(startedAt: string | null) {
  if (!startedAt) return "—";
  const minutes = Math.max(0, Math.floor((Date.now() - new Date(startedAt).getTime()) / 60000));
  if (minutes < 60) return `${minutes}m`;
  if (minutes < 48 * 60) return `${Math.floor(minutes / 60)}h`;
  return `${Math.floor(minutes / 1440)}d`;
}

/** Pod list of one workload, shaped like `kubectl get pods -o wide`. Fetched when the row is opened. */
export function WorkloadPods({ target }: { target: PodTarget }) {
  const t = useTranslations("adminDeployments");
  const query = useQuery({
    queryKey: ["workload-pods", target],
    queryFn: () => apiFetch<{ pods: WorkloadPod[] }>(podsUrl(target)).then((r) => r.pods),
    refetchInterval: 15_000,
  });
  if (query.isPending) return <p className="text-xs text-muted-foreground" aria-busy="true">{t("podsLoading")}</p>;
  if (query.isError) return <p role="alert" className="text-xs text-destructive">{query.error.message}</p>;
  if (!query.data.length) return <p className="text-xs text-muted-foreground">{t("podsEmpty")}</p>;
  const pools = new Set(query.data.map((p) => p.workload)).size > 1;
  return (
    <table className="w-full text-xs" data-testid="workload-pods">
      <thead>
        <tr className="text-left text-muted-foreground">
          {(["podName", "podReady", "podStatus", "podRestarts", "podAge", "podNode"] as const).map((k) => (
            <th key={k} className="py-1 pr-4 font-normal">{t(k)}</th>
          ))}
        </tr>
      </thead>
      <tbody className="font-mono">
        {query.data.map((p) => (
          <tr key={p.name} className="border-t">
            <td className="py-1 pr-4 break-all">
              {p.name}
              {pools && <span className="ml-2 font-sans text-muted-foreground">{p.workload}</span>}
            </td>
            <td className="py-1 pr-4 tabular-nums">{p.ready}/{p.containers}</td>
            <td className="py-1 pr-4">
              <Badge variant={p.status === "Running" && p.ready === p.containers ? "default" : p.status === "Running" || p.status === "Pending" || p.status === "ContainerCreating" || p.status === "PodInitializing" || p.status === "Terminating" ? "secondary" : "destructive"}>
                {p.status}
              </Badge>
            </td>
            <td className="py-1 pr-4 tabular-nums">{p.restarts}</td>
            <td className="py-1 pr-4">{age(p.started_at)}</td>
            <td className="py-1">{p.node ?? "—"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
