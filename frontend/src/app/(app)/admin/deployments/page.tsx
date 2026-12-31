"use client";

import { Fragment, Suspense, useState } from "react";
import Link from "next/link";
import { AlertTriangle, ChevronRight, Loader2, ScrollText, Server } from "lucide-react";
import { useTranslations } from "next-intl";

import {
  ExternalServing,
  useDeploymentCapacities,
  useExternalServings,
  useK8sClusterSettings,
  useLlmdReleases,
  useModelDeployments,
} from "@/hooks/use-api";
import type { DeploymentCapacity, ModelDeployment } from "@/types";
import { ServingScopeFilter, useClusterName, useServingScope } from "@/components/serving-scope-filter";
import { clusterKey, inScope, isScoped } from "@/lib/serving-scope";
import { AdminDeployFromRecipeButton } from "@/components/deploy-from-recipe-dialog";
import { Badge } from "@/components/ui/badge";
import { LiveChangedBadge } from "@/components/deployment-live-changes";
import { ServingDeployTabs } from "@/components/serving-deploy-tabs";
import { ServingRoleView, TeamServingHome } from "@/components/team-serving";
import { Button } from "@/components/ui/button";
import { WorkloadPods } from "@/components/workload-pods";
import { shortImage } from "@/lib/short-text";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

/** Status → badge style. Ready=green, Failed/Missing=red, others=neutral. */
function StatusBadge({ status }: { status: string }) {
  const variant =
    status === "Ready" ? "default" : status === "Failed" || status === "Missing" ? "destructive" : "secondary";
  return <Badge variant={variant}>{status}</Badge>;
}

/** Cluster and namespace have no column: the head row of each group names them. */
const COLUMNS = 5;

/** The image under a workload's name; the full address with its registry on hover. */
function ImageName({ image }: { image: string }) {
  return <span className="wrap-anywhere" title={image} data-testid="workload-image">{shortImage(image)}</span>;
}

function externalKey(s: ExternalServing) {
  return `${s.cluster_id ?? "default"}/${s.namespace}/${s.deployment_name}`;
}

/** New-recipe page pre-filled by reverse-parsing this external Deployment. */
function externalRecipeHref(s: ExternalServing) {
  const qs = new URLSearchParams({ from: "external", namespace: s.namespace, name: s.deployment_name });
  if (s.cluster_id) qs.set("cluster", s.cluster_id);
  return `/admin/recipes/new?${qs.toString()}`;
}

/** GPUs a portal deployment requests in total (P/D: both pools). */
function deploymentGpus(d: ModelDeployment): number {
  if (d.serving_mode !== "pd") return d.gpu_count * d.replicas;
  return (["prefill", "decode"] as const).reduce((sum, role) => {
    const pool = d.pd_config?.[role];
    return sum + (pool?.gpu_count ?? d.gpu_count) * (pool?.replicas ?? 1);
  }, 0);
}

type Group = { key: string; clusterId: string | null; namespace: string; deployments: ModelDeployment[]; servings: ExternalServing[] };

/** Portal deployments and external servings bucketed by cluster → namespace. */
function groupByScope(deployments: ModelDeployment[], servings: ExternalServing[], clusterName: (id: string | null) => string): Group[] {
  const groups = new Map<string, Group>();
  const bucket = (clusterId: string | null, namespace: string) => {
    const key = `${clusterKey(clusterId)}/${namespace}`;
    if (!groups.has(key)) groups.set(key, { key, clusterId, namespace, deployments: [], servings: [] });
    return groups.get(key)!;
  };
  deployments.forEach((d) => bucket(d.cluster_id, d.namespace).deployments.push(d));
  servings.forEach((s) => bucket(s.cluster_id, s.namespace).servings.push(s));
  return [...groups.values()].sort(
    (a, b) => clusterName(a.clusterId).localeCompare(clusterName(b.clusterId)) || a.namespace.localeCompare(b.namespace),
  );
}

export default function DeploymentsPage() {
  // useSearchParams (the scope filter) needs a Suspense boundary for static prerendering.
  return (
    <Suspense fallback={<div className="h-64 animate-pulse rounded-lg bg-muted" />}>
      <ServingRoleView member={<TeamServingHome />}><DeploymentsList /></ServingRoleView>
    </Suspense>
  );
}

// The list answers one question: how many requests a minute can this deployment take?
function CapacityCell({ capacity }: { capacity?: DeploymentCapacity }) {
  const t = useTranslations("deploymentCapacity");
  const usable = capacity?.rates && (capacity.status === "valid" || capacity.status === "scaled");
  return (
    <TableCell className="text-right tabular-nums" data-testid="capacity-cell">
      {usable ? capacity.rates!.rpm.toLocaleString() : "—"}
      {capacity?.status === "scaled" && <Badge variant="outline" className="ml-1 text-[10px]">{t("badgeScaled")}</Badge>}
      {capacity?.status === "stale" && <Badge variant="outline" className="ml-1 text-[10px]">{t("badgeStale")}</Badge>}
    </TableCell>
  );
}

function DeploymentsList() {
  const t = useTranslations("adminDeployments");
  const tc = useTranslations("deploymentCapacity");
  // A failed capacity query leaves the column blank; it must not take the list down.
  const { data: capacities } = useDeploymentCapacities();
  const ts = useTranslations("serving");
  const settings = useK8sClusterSettings();
  const [scope, setScope] = useServingScope(settings.data);
  const clusterName = useClusterName();
  const { data: deployments, isLoading, error: deploymentsError } = useModelDeployments();
  // The release name is not on the deployment row; the release list is a database read.
  const { data: llmdReleases } = useLlmdReleases();
  const releaseName = (id: string | null) => (id ? llmdReleases?.find((r) => r.id === id)?.name ?? null : null);
  const { data: external, isLoading: externalLoading, error: externalError } = useExternalServings(settings.data ? scope : null);

  const [expandedKey, setExpandedKey] = useState<string | null>(null);

  if (!settings.data) {
    return settings.isError ? <p role="alert">{settings.error.message}</p>
      : <div className="h-64 animate-pulse rounded-lg bg-muted" aria-busy="true" />;
  }

  const loading = isLoading || externalLoading;
  const allServings = external?.servings ?? [];
  const scanErrors = external?.errors ?? [];
  const scopeItems = [...(deployments ?? []), ...(external?.scopes ?? [])];
  const groups = groupByScope(
    (deployments ?? []).filter((d) => inScope(scope, d)),
    allServings.filter((s) => inScope(scope, s)),
    clusterName,
  );
  const hasErrors = !!(deploymentsError || externalError || scanErrors.length);
  // Cluster-side totals for the selected scope: workloads, and the pods and GPUs behind them.
  const workloads = groups.flatMap((g) => [...g.deployments, ...g.servings]);
  const stats = {
    workloads: workloads.length,
    ready: workloads.filter((w) => w.status === "Ready").length,
    pods: `${workloads.reduce((n, w) => n + (w.ready_replicas ?? 0), 0)} / ${workloads.reduce((n, w) => n + (w.replicas ?? 0), 0)}`,
    gpus: groups.reduce((n, g) => n + g.deployments.reduce((sum, d) => sum + deploymentGpus(d), 0), 0),
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold flex items-center gap-2"><Server className="size-5" />{t("pageTitle")}</h1>
          <p className="text-muted-foreground mt-1">{t("pageDescription")}</p>
        </div>
        <AdminDeployFromRecipeButton scope={scope} />
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <ServingDeployTabs scope={scope} />
        <ServingScopeFilter scope={scope} onChange={setScope} items={scopeItems} settings={settings.data} />
      </div>

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4" data-testid="workload-stats">
        {(["workloads", "ready", "pods", "gpus"] as const).map((k) => (
          <Card key={k}>
            <CardContent className="pt-6">
              <div className="text-sm text-muted-foreground" title={k === "gpus" ? ts("groupGpuHint") : undefined}>{t(`stat.${k}`)}</div>
              <div className="text-2xl font-bold tabular-nums">{loading ? "–" : stats[k]}</div>
            </CardContent>
          </Card>
        ))}
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">{t("listTitle")}</CardTitle>
          <CardDescription>{t("listHint")}</CardDescription>
        </CardHeader>
        <CardContent>
          {hasErrors && (
            <div role="alert" className="mb-3 flex items-start gap-2 rounded-md border border-yellow-300 bg-yellow-50 dark:bg-yellow-950/30 px-4 py-3 text-sm">
              <AlertTriangle className="mt-0.5 size-4 shrink-0 text-yellow-600" />
              <div>
                <p>{t("scanErrors")}</p>
                {deploymentsError && <p>{deploymentsError.message}</p>}
                {externalError && <p>{externalError.message}</p>}
                {scanErrors.map((e) => (
                  <p key={`${e.cluster}/${e.namespace}`}>
                    <span className="font-mono">{[e.cluster, e.namespace].filter(Boolean).join("/")}</span> · {e.message}
                  </p>
                ))}
              </div>
            </div>
          )}
          {loading ? (
            <div className="flex justify-center py-12"><Loader2 className="size-5 animate-spin text-muted-foreground" /></div>
          ) : groups.length === 0 ? !hasErrors && (
            <div className="flex flex-col items-center justify-center rounded-lg border border-dashed py-16">
              <Server className="size-10 text-muted-foreground mb-3" />
              <p className="text-muted-foreground">{isScoped(scope) ? ts("scopeEmpty") : t("empty")}</p>
            </div>
          ) : (
            <div className="rounded-md border">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t("colWorkload")}</TableHead>
                    <TableHead>{t("colStatus")}</TableHead>
                    <TableHead className="text-right">{t("colReplicas")}</TableHead>
                    <TableHead className="text-right">{tc("colCapacity")}</TableHead>
                    <TableHead></TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {groups.map((g) => {
                    const ready = g.deployments.filter((d) => d.status === "Ready").length + g.servings.filter((s) => s.status === "Ready").length;
                    const gpus = g.deployments.reduce((sum, d) => sum + deploymentGpus(d), 0);
                    return (
                      <Fragment key={g.key}>
                        <TableRow className="bg-muted/40 hover:bg-muted/40" data-testid="scope-group">
                          <TableCell colSpan={COLUMNS} className="py-1.5">
                            <span className="font-mono text-xs font-medium">{clusterName(g.clusterId)} / {g.namespace}</span>
                            <span className="ml-3 text-xs text-muted-foreground" title={ts("groupGpuHint")}>
                              {ts("groupSummary", { count: g.deployments.length + g.servings.length, ready, gpus })}
                            </span>
                          </TableCell>
                        </TableRow>
                  {g.deployments.map((d) => {
                    const open = expandedKey === d.id;
                    const objects = Object.entries(d.k8s_names ?? {}).filter(([kind]) => kind.endsWith("deployment")).map(([, name]) => name);
                    return (
                    <Fragment key={d.id}>
                    <TableRow
                      className="cursor-pointer hover:bg-muted/50"
                      aria-expanded={open}
                      onClick={() => setExpandedKey(open ? null : d.id)}
                    >
                      <TableCell className="min-w-64 font-medium whitespace-normal">
                        <div className="flex flex-wrap items-center gap-1">
                          <Link
                            href={`/admin/deployments/${d.id}`}
                            className="mr-1 wrap-anywhere hover:underline"
                            onClick={(e) => e.stopPropagation()}
                          >
                            {d.model_name}
                          </Link>
                          <Badge variant="secondary" className="font-mono text-[10px] uppercase">{d.engine}</Badge>
                          {d.serving_mode === "pd" && <Badge variant="outline" className="text-[10px]" data-testid="pd-badge">{t("pdBadge")}</Badge>}
                          {d.gpu_type && <Badge variant="outline" className="font-mono text-[10px]">{d.gpu_type}</Badge>}
                          {(d.llmd_stack_count ?? 0) > 0 && (
                            <Badge variant="outline" className="text-[10px]" title={t("llmdLinkedHint", { count: d.llmd_stack_count ?? 0 })}>llm-d ×{d.llmd_stack_count}</Badge>
                          )}
                          {releaseName(d.llmd_release_id) && (
                            <Badge variant="outline" className="text-[10px]" data-testid="llmd-release-badge" title={t("llmdReleaseHint")}>{releaseName(d.llmd_release_id)}</Badge>
                          )}
                          {d.recipe_id && (
                            <Badge asChild variant="outline" className="gap-1 text-[10px]">
                              <Link href={`/admin/recipes/${d.recipe_id}`} onClick={(e) => e.stopPropagation()} title={t("recipeLinkedHint")}>
                                <ScrollText className="size-3" />{d.recipe_name ?? t("recipeLabel")}
                              </Link>
                            </Badge>
                          )}
                        </div>
                        <div className="mt-1 flex flex-wrap gap-x-3 font-mono text-xs font-normal text-muted-foreground">
                          {objects.length > 0 && (
                            <span className="wrap-anywhere" data-testid="k8s-object-names" title={t("k8sObjectHint")}>
                              {objects.map((name) => `deploy/${name}`).join(" · ")}
                            </span>
                          )}
                          <ImageName image={d.image} />
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-col items-start gap-1">
                          <StatusBadge status={d.status} />
                          {d.live_changes && <LiveChangedBadge label={t("liveChangedBadge")} className="text-[10px]" />}
                        </div>
                      </TableCell>
                      <TableCell className="text-right tabular-nums">
                        {d.serving_mode === "pd" && d.pd_summary ? d.pd_summary : `${d.ready_replicas}/${d.replicas}`}
                      </TableCell>
                      <CapacityCell capacity={capacities?.[d.id]} />
                      <TableCell>
                        <span className="flex items-center justify-end gap-1">
                          <Button asChild variant="ghost" size="sm" className="h-7 text-xs" title={t("saveAsRecipe")}>
                            <Link href={`/admin/recipes/new?from=deployment&id=${d.id}`} onClick={(e) => e.stopPropagation()}>
                              <ScrollText className="size-3.5" />
                            </Link>
                          </Button>
                          <ChevronRight className={`size-4 text-muted-foreground transition-transform ${open ? "rotate-90" : ""}`} />
                        </span>
                      </TableCell>
                    </TableRow>
                    {open && (
                      <TableRow className="bg-muted/30 hover:bg-muted/30">
                        <TableCell colSpan={COLUMNS} className="whitespace-normal"><div className="py-2"><WorkloadPods target={{ id: d.id }} /></div></TableCell>
                      </TableRow>
                    )}
                    </Fragment>
                    );
                  })}
                  {g.servings.map((s) => {
                    const key = externalKey(s);
                    const expanded = expandedKey === key;
                    return (
                      <Fragment key={key}>
                        <TableRow
                          className="cursor-pointer hover:bg-muted/50"
                          onClick={() => setExpandedKey(expanded ? null : key)}
                        >
                          <TableCell className="min-w-64 font-medium whitespace-normal">
                            <div className="flex flex-wrap items-center gap-1">
                              <span className="mr-1 wrap-anywhere">{s.deployment_name}</span>
                              <Badge variant="outline" className="text-[10px]">{t("externalBadge")}</Badge>
                              <Badge variant="secondary" className="font-mono text-[10px] uppercase">{s.engine}</Badge>
                            </div>
                            <div className="mt-1 font-mono text-xs font-normal text-muted-foreground"><ImageName image={s.image} /></div>
                          </TableCell>
                          <TableCell><StatusBadge status={s.status} /></TableCell>
                          <TableCell className="text-right tabular-nums">{s.ready_replicas}/{s.replicas}</TableCell>
                          <CapacityCell />
                          <TableCell>
                            <span className="flex items-center justify-end">
                              <Button asChild variant="ghost" size="sm" className="h-7 text-xs" title={t("saveAsRecipe")}>
                                <Link href={externalRecipeHref(s)} onClick={(e) => e.stopPropagation()}>
                                  <ScrollText className="size-3.5" />
                                </Link>
                              </Button>
                            </span>
                          </TableCell>
                        </TableRow>
                        {expanded && (
                          <TableRow className="bg-muted/30 hover:bg-muted/30">
                            <TableCell colSpan={COLUMNS} className="whitespace-normal">
                              <div className="space-y-1 py-2 font-mono text-xs wrap-anywhere">
                                <p className="text-muted-foreground font-sans">{t("externalHint")}</p>
                                {s.model_path && <p>--model: {s.model_path}</p>}
                                {s.args.length > 0 && <p>args: {s.args.join(" ")}</p>}
                                {Object.keys(s.labels).length > 0 && (
                                  <p>labels: {Object.entries(s.labels).map(([k, v]) => `${k}=${v}`).join(", ")}</p>
                                )}
                                <div className="py-1 font-sans">
                                  <WorkloadPods target={{ cluster_id: s.cluster_id, namespace: s.namespace, deployment_name: s.deployment_name }} />
                                </div>
                                <p className="pt-1 font-sans">
                                  <Link href={externalRecipeHref(s)} className="inline-flex items-center gap-1 text-primary hover:underline">
                                    <ScrollText className="size-3.5" />{t("saveAsRecipeExternal")}
                                  </Link>
                                </p>
                              </div>
                            </TableCell>
                          </TableRow>
                        )}
                      </Fragment>
                    );
                  })}
                      </Fragment>
                    );
                  })}
                </TableBody>
              </Table>
            </div>
          )}
        </CardContent>
      </Card>

    </div>
  );
}
