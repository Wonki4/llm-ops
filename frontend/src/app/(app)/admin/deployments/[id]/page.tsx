"use client";

import { DeploymentCapacityCard } from "@/components/deployment-capacity";
import { LiveChangedBadge, LiveChangesCard } from "@/components/deployment-live-changes";
import { KVObservations } from "@/components/kv-observations";
import { useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { ServingRoleView, TeamDeploymentDetail } from "@/components/team-serving";
import Link from "next/link";
import { ArrowLeft, Loader2, RefreshCw, ScrollText, Trash2, Server, AlertTriangle } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";
import { useLocaleTag, parseServerDate } from "@/lib/locale";
import { accessLogFilterArgs, configuredEngineFlags } from "@/lib/serving-engines";
import { type PdRole, PD_ROLES, PD_VLLM_PORT, effectiveRole, roleLaunchArgs } from "@/lib/pd-serving";

import {
  useDeploymentManifests,
  useModelDeployment,
  useModelDeploymentEvents,
  useScaleDeployment,
  useDeleteModelDeployment,
  useRetryAggregatedRouter,
} from "@/hooks/use-api";
import type { ModelDeployment, ModelDeploymentEvent, ProbeDefaults, ProbeSpec } from "@/types";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ManifestYamlView } from "@/components/manifest-yaml-view";
import { LIVENESS_DEFAULTS, READINESS_DEFAULTS, STARTUP_DEFAULTS, rolloutSummary } from "@/components/pool-config-cards";

function StatusBadge({ status }: { status: string }) {
  const variant =
    status === "Ready" ? "default" : status === "Failed" || status === "Missing" ? "destructive" : "secondary";
  return <Badge variant={variant}>{status}</Badge>;
}

function Field({ label, children, mono }: { label: string; children: React.ReactNode; mono?: boolean }) {
  return (
    <div className="space-y-1">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className={`text-sm ${mono ? "font-mono break-all" : ""}`}>{children}</div>
    </div>
  );
}

function ReplicaForm({ id, role, desired, name }: { id: string; role?: PdRole; desired: number; name: string }) {
  const t = useTranslations("adminDeployments");
  const [draft, setDraft] = useState<string | null>(null);
  const scale = useScaleDeployment(id, role);
  const value = draft ?? String(desired);
  const replicas = Number(value);
  const valid = /^\d+$/.test(value) && Number.isInteger(replicas) && replicas <= 2147483647;
  const disabled = scale.isPending || !valid || replicas === desired;

  return (
    <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => {
      event.preventDefault();
      if (disabled) return;
      scale.mutate(replicas, {
        onSuccess: () => {
          setDraft(null);
          toast.success(t("replicasUpdated", { name, count: replicas }));
        },
        onError: (error) => toast.error(error.message),
      });
    }}>
      <label className="space-y-1 text-xs text-muted-foreground">
        <span>{t("desiredReplicas")}</span>
        <Input type="number" min={0} max={2147483647} step={1} required className="h-8 w-24"
          aria-label={t("replicaInputLabel", { name })} disabled={scale.isPending}
          value={value} onChange={(event) => setDraft(event.target.value)} />
      </label>
      <Button type="submit" variant="outline" size="sm" disabled={disabled}>
        {scale.isPending && <Loader2 className="size-3.5 animate-spin" />}
        {t("applyReplicas")}
      </Button>
    </form>
  );
}

/**
 * `GET /health · delay 10s · every 15s · timeout 3s · fail ×3 · success ×1` with portal defaults filled in;
 * `GET :8208/health` when the probe checks a port other than the serving port.
 */
function probeSummary(spec: ProbeSpec | null, d: ProbeDefaults): string {
  const p = spec ?? {};
  return [
    `GET ${p.port ? `:${p.port}` : ""}${p.path ?? d.path}`,
    `delay ${p.initial_delay_seconds ?? d.initial_delay_seconds}s`,
    `every ${p.period_seconds ?? d.period_seconds}s`,
    `timeout ${p.timeout_seconds ?? d.timeout_seconds}s`,
    `fail ×${p.failure_threshold ?? d.failure_threshold}`,
    `success ×${p.success_threshold ?? d.success_threshold}`,
  ].join(" · ");
}

function sevColor(sev: string): string {
  if (sev === "error") return "bg-destructive";
  if (sev === "warning") return "bg-amber-500";
  return "bg-muted-foreground/50";
}

function MountedStorages({ dep }: { dep: ModelDeployment }) {
  const ts = useTranslations("storages");
  if (!dep.storages?.length) return null;
  return (
    <Card data-testid="deployment-storages">
      <CardHeader className="flex flex-row items-center gap-2 space-y-0">
        <CardTitle className="text-base">{ts("volumes")}</CardTitle>
        {(dep.storage_stale?.length ?? 0) > 0 && <Badge variant="destructive">{ts("stale")}</Badge>}
      </CardHeader>
      <CardContent className="space-y-1 font-mono text-xs">
        {dep.storages.map((s) => (
          <div key={s.storage_id} className="flex flex-wrap gap-2">
            <Link className="underline" href={`/admin/storages/${s.storage_id}`}>{s.volume_name}</Link>
            <span>{s.mount_path}</span>
            <span className="text-muted-foreground">{s.read_only ? "ro" : "rw"}</span>
            <span className="text-muted-foreground">
              → {s.resolved.type === "pvc" ? `PVC ${s.resolved.claim_name} (${s.resolved.namespace})` : `NFS ${s.resolved.nfs_server}:${s.resolved.nfs_path}`}
            </span>
            {dep.storage_stale?.includes(s.storage_id) && <span className="text-destructive">●</span>}
          </div>
        ))}
      </CardContent>
    </Card>
  );
}

function DeploymentYaml({ id }: { id: string }) {
  const t = useTranslations("adminDeployments");
  const yaml = useDeploymentManifests(id);
  return (
    <Card className="min-w-0">
      <CardHeader className="flex flex-row items-center justify-between gap-3">
        <CardTitle className="text-base">{t("liveYaml")}</CardTitle>
        <Button type="button" variant="outline" size="sm" disabled={yaml.isFetching} onClick={() => yaml.refetch()}>
          <RefreshCw className={yaml.isFetching ? "size-3.5 animate-spin" : "size-3.5"} />{t("refreshYaml")}
        </Button>
      </CardHeader>
      <CardContent className="min-w-0 space-y-2">
        {yaml.isPending && <p className="text-sm text-muted-foreground">{t("loadingYaml")}</p>}
        {yaml.isError && <p role="alert" className="text-sm text-destructive">{t("yamlError")} {yaml.error.message}</p>}
        {yaml.data && !yaml.isError && (
          <>
            {yaml.data.missing.length > 0 && (
              <p className="break-all text-sm text-muted-foreground">{t("yamlMissing", { names: yaml.data.missing.join(", ") })}</p>
            )}
            <ManifestYamlView manifests={yaml.data.manifests} refreshing={yaml.isFetching} />
          </>
        )}
      </CardContent>
    </Card>
  );
}

export default function DeploymentDetailPage() {
  const { id } = useParams<{ id: string }>();
  return <ServingRoleView member={<TeamDeploymentDetail id={id} />}><AdminDeploymentDetail /></ServingRoleView>;
}

function AdminDeploymentDetail() {
  const t = useTranslations("adminDeployments");
  const tv = useTranslations("recipeValidation");
  const localeTag = useLocaleTag();
  const params = useParams();
  const router = useRouter();
  const id = String(params.id);

  const { data: dep, isLoading } = useModelDeployment(id);
  const { data: events } = useModelDeploymentEvents(id);
  const deleteMut = useDeleteModelDeployment();
  const retryRouter = useRetryAggregatedRouter(id);
  const common = useTranslations("common");

  const fmt = (d: string | null) => (d ? parseServerDate(d).toLocaleString(localeTag) : "-");

  const handleDelete = () => {
    if (!dep) return;
    if (!window.confirm(t("deleteConfirm", { name: dep.model_name }))) return;
    deleteMut.mutate(dep.id, {
      onSuccess: () => { toast.success(t("deleteSuccess")); router.push("/admin/deployments"); },
      onError: (e) => toast.error(e instanceof Error ? e.message : t("deleteFailed")),
    });
  };

  if (isLoading) {
    return <div className="flex justify-center py-16"><Loader2 className="size-6 animate-spin text-muted-foreground" /></div>;
  }
  if (!dep) {
    return (
      <div className="space-y-4">
        <Link href="/admin/deployments" className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="size-4" />{t("backToList")}
        </Link>
        <p className="text-sm text-muted-foreground">{t("notFound")}</p>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="space-y-3">
        <Link href="/admin/deployments" className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="size-4" />{t("backToList")}
        </Link>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <Server className="size-5" />
            <h1 className="text-2xl font-bold">{dep.model_name}</h1>
            {dep.validation_id && <Link className="text-sm underline" href={`/admin/benchmarks/validations/${dep.validation_id}`}>{tv("parentJob")}</Link>}
            <StatusBadge status={dep.status} />
            {dep.live_changes && <a href="#live-changes"><LiveChangedBadge label={t("liveChangedBadge")} /></a>}
            <Badge variant="secondary" className="font-mono text-[10px] uppercase">{dep.engine}</Badge>
            {dep.serving_mode === "pd" && <Badge variant="outline" className="text-[10px]" data-testid="pd-badge">{t("pdBadge")}</Badge>}
            {dep.gpu_type && <Badge variant="outline" className="font-mono text-[10px]">{dep.gpu_type}</Badge>}
            <span className="text-sm text-muted-foreground tabular-nums">
              {dep.serving_mode === "pd" && dep.pd_summary ? dep.pd_summary : `${dep.ready_replicas}/${dep.replicas} ready`}
            </span>
            {dep.recipe_id && (
              <Badge asChild variant="outline" className="gap-1">
                <Link href={`/admin/recipes/${dep.recipe_id}`} title={t("recipeLinkedHint")}>
                  <ScrollText className="size-3" />{dep.recipe_name ?? t("recipeLabel")}
                </Link>
              </Badge>
            )}
          </div>
          <div className="flex items-center gap-2">
            {!["candidate", "retired"].includes(dep.validation_state ?? "") && <Button asChild variant="outline" size="sm" data-testid="reapply-button">
              <Link href={`/admin/deployments/${dep.id}/reapply`}>
                <RefreshCw className="size-3.5" />{t("reapplyButton")}
              </Link>
            </Button>}
            <Button asChild variant="outline" size="sm">
              <Link href={`/admin/recipes/new?from=deployment&id=${dep.id}`}>
                <ScrollText className="size-3.5" />{t("saveAsRecipe")}
              </Link>
            </Button>
            <Button variant="outline" size="sm" className="text-destructive hover:text-destructive" onClick={handleDelete} disabled={deleteMut.isPending || dep.validation_state === "candidate" || dep.validation_state === "retired"}>
              {deleteMut.isPending ? <Loader2 className="size-3.5 animate-spin" /> : <Trash2 className="size-3.5" />}{t("deleteButton")}
            </Button>
          </div>
        </div>
        {dep.status_message && (
          <div className="flex items-start gap-2 rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-sm">
            <AlertTriangle className="size-4 shrink-0 text-amber-500 mt-0.5" />
            <span className="text-muted-foreground">{dep.status_message}</span>
          </div>
        )}
      </div>

      {/* Runtime status */}
      <Card>
        <CardHeader><CardTitle className="text-base">{t("statusSection")}</CardTitle></CardHeader>
        <CardContent>
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-3">
            <Field label={t("colStatus")}><StatusBadge status={dep.status} /></Field>
            <Field label={t("colReplicas")} mono>
              {dep.serving_mode === "pd" && dep.pd_summary ? dep.pd_summary : `${dep.ready_replicas}/${dep.replicas}`}
            </Field>
            <Field label={t("serviceIp")} mono>{dep.service_cluster_ip || "-"}</Field>
            <Field label={t("lastSynced")}>{fmt(dep.last_synced_at)}</Field>
            {dep.serving_mode !== "pd" && !["candidate", "retired"].includes(dep.validation_state ?? "") && (
              <ReplicaForm id={dep.id} desired={dep.replicas} name={dep.model_name} />
            )}
          </div>
        </CardContent>
      </Card>

      <LiveChangesCard dep={dep} />
      {!["candidate", "retired"].includes(dep.validation_state ?? "") && <DeploymentCapacityCard deploymentId={dep.id} />}
      <KVObservations rows={dep.kv_observations} />
      {/* Prefill / decode pools + the router they register through */}
      {dep.serving_mode === "pd" && (
        <Card data-testid="pd-section">
          <CardHeader><CardTitle className="text-base">{t("pdSection")}</CardTitle></CardHeader>
          <CardContent className="space-y-4">
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {PD_ROLES.map((role) => {
                const st = dep.pd_status?.[role];
                const eff = effectiveRole(dep, dep.pd_config?.[role]);
                const args = roleLaunchArgs(dep, role);
                const cpu = eff.cpu_request || eff.cpu_limit ? `CPU ${eff.cpu_request ?? "-"} / ${eff.cpu_limit ?? "-"}` : null;
                const mem = eff.memory_request || eff.memory_limit ? `Mem ${eff.memory_request ?? "-"} / ${eff.memory_limit ?? "-"}` : null;
                return (
                  <div key={role} className="space-y-3 rounded-md border p-3" data-testid={`pd-role-${role}`}>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium">{t(role === "prefill" ? "pdPrefill" : "pdDecode")}</span>
                      {st?.status && <StatusBadge status={st.status} />}
                      <span className="text-sm text-muted-foreground tabular-nums">
                        {st ? `${st.ready}/${st.desired}` : `–/${eff.replicas ?? 1}`}
                      </span>
                      <span className="ml-auto font-mono text-[11px] text-muted-foreground">{t("pdPort")} {PD_VLLM_PORT[role]}</span>
                    </div>
                    {!["candidate", "retired"].includes(dep.validation_state ?? "") && <ReplicaForm id={dep.id} role={role} desired={eff.replicas ?? 1} name={t(role === "prefill" ? "pdPrefill" : "pdDecode")} />}
                    {st?.message && <p className="text-xs text-muted-foreground">{st.message}</p>}
                    <details>
                      <summary className="cursor-pointer text-sm text-muted-foreground">{t("configSection")}</summary>
                      <div className="mt-3 space-y-3">
                        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                          <Field label={t("colImage")} mono>{eff.image}</Field>
                          <Field label={t("modelPath")} mono>{eff.model_path}</Field>
                          <Field label={t("pdResources")} mono>
                            {eff.gpu_count ?? 0} × {eff.gpu_resource_key}
                            {eff.gpu_type ? ` · ${eff.gpu_type}` : ""}{cpu ? ` · ${cpu}` : ""}{mem ? ` · ${mem}` : ""}
                          </Field>
                          <Field label={t("pdStorage")} mono>{(eff.storages ?? []).length ? (eff.storages ?? []).map((s) => s.mount_path).join(", ") : "-"}</Field>
                          <Field label={t("probeReadiness")} mono>{probeSummary(eff.probes?.readiness ?? null, READINESS_DEFAULTS)}</Field>
                          <Field label={t("probeStartup")} mono>{probeSummary(eff.probes?.startup ?? null, STARTUP_DEFAULTS)}</Field>
                          <Field label={t("pdPlacement")} mono>
                            {eff.node_selector && Object.keys(eff.node_selector).length > 0
                              ? Object.entries(eff.node_selector).map(([k, v]) => `${k}=${v}`).join(", ")
                              : "-"}
                            {eff.runtime?.shm_size_gi ? ` · shm ${eff.runtime.shm_size_gi}Gi` : ""}
                            {eff.runtime?.host_ipc ? " · hostIPC" : ""}{eff.runtime?.privileged ? " · privileged" : ""}
                          </Field>
                        </div>
                        <div className="space-y-1">
                          <div className="text-xs text-muted-foreground">{t("pdLaunchArgs")}</div>
                          <code className="block whitespace-pre-wrap break-all rounded-md border bg-muted/40 p-2 text-xs font-mono">{args.join(" ")}</code>
                        </div>
                      </div>
                    </details>
                  </div>
                );
              })}
            </div>
            <div className="rounded-md border p-3" data-testid="pd-router">
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <Badge variant="outline">llm-d</Badge>
                <span className="font-medium">{t("pdRouter")}</span>
                {dep.router_stack ? (
                  <>
                    <Link href={`/admin/llmd/${dep.router_stack.id}`} className="hover:underline">{dep.router_stack.name}</Link>
                    {dep.router_stack.health_status && (
                      <Badge variant={dep.router_stack.health_status === "Healthy" ? "default" : "secondary"}>{dep.router_stack.health_status}</Badge>
                    )}
                    {dep.router_stack.sync_status && <Badge variant="secondary">{dep.router_stack.sync_status}</Badge>}
                    <span className="font-mono text-xs text-muted-foreground">{t("pdRouterHost")} {dep.router_stack.ingress_host}</span>
                    <span className="text-xs text-muted-foreground">
                      {dep.router_stack.created_by_deployment ? t("pdRouterCreated") : t("pdRouterLinked")}
                    </span>
                  </>
                ) : (
                  <span className="text-xs text-amber-600 dark:text-amber-400">{t("pdRouterNone")}</span>
                )}
              </div>
              {(() => {
                const r = dep.pd_config?.router ?? {};
                const image = r.epp_registry || r.epp_repository || r.epp_tag
                  ? `${r.epp_registry ?? "…"}/${r.epp_repository ?? "…"}:${r.epp_tag ?? "…"}`
                  : null;
                const parts = [
                  image ? `${t("pdEpp")} ${image}` : null,
                  r.epp_replicas ? `${t("pdEpp")} ×${r.epp_replicas}` : null,
                  r.ingress_class ? `${t("pdIngressClass")} ${r.ingress_class}` : null,
                  `peakPrefillThroughput ${r.peak_prefill_throughput ?? 33821}`,
                  `maxPrefixTokensToMatch ${r.prefix_tokens_to_match ?? 131072}`,
                ].filter(Boolean);
                return <div className="mt-2 font-mono text-[11px] text-muted-foreground">{parts.join(" · ")}</div>;
              })()}
              {dep.pd_status?.router && dep.pd_status.router.ready === false && dep.pd_status.router.reason && (
                <p className="mt-2 text-xs text-muted-foreground">{t("pdRouterWaiting", { reason: dep.pd_status.router.reason })}</p>
              )}
            </div>
          </CardContent>
        </Card>
      )}

      <DeploymentYaml key={dep.id} id={dep.id} />

      {!["candidate", "retired"].includes(dep.validation_state ?? "") && (
        <p className="text-sm text-muted-foreground">
          {t("modelManagementHint")}{" "}
          <Link
            className="text-primary hover:underline" data-testid="model-management-link"
            href={`/admin/models/detail/${(dep.litellm_model_name || dep.model_name).split("/").map(encodeURIComponent).join("/")}?tab=connections`}
          >{t("modelManagementLink")}</Link>
        </p>
      )}

      <details className="rounded-xl border bg-card py-4">
        <summary className="cursor-pointer px-6 text-sm font-medium">{t("configSection")}</summary>
        <div className="mt-4 px-6">
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-3">
            {dep.serving_mode !== "pd" && !["candidate", "retired"].includes(dep.validation_state ?? "") && (
              <>
                <Field label={t("modelPath")} mono>{dep.model_path}</Field>
                <Field label={t("colImage")} mono>{dep.image}</Field>
              </>
            )}
            <Field label={t("colNamespace")} mono>{dep.namespace}</Field>
            <Field label={t("cluster")} mono>{dep.cluster_id || t("portalDefault")}</Field>
            {dep.serving_mode !== "pd" && !["candidate", "retired"].includes(dep.validation_state ?? "") && (
              <>
                <Field label={t("colGpu")} mono>{dep.gpu_count} × {dep.gpu_resource_key}</Field>
                <Field label={t("gpuType")} mono>
                  {dep.gpu_type ?? "-"}
                  {dep.node_selector && Object.keys(dep.node_selector).length > 0 && (
                    <span className="ml-2 text-xs text-muted-foreground">{Object.entries(dep.node_selector).map(([k, v]) => `${k}=${v}`).join(", ")}</span>
                  )}
                </Field>
                <Field label="CPU" mono>{dep.cpu_request || dep.cpu_limit ? `${dep.cpu_request ?? "-"} / ${dep.cpu_limit ?? "-"}` : "-"}</Field>
                <Field label={t("memory")} mono>{dep.memory_request || dep.memory_limit ? `${dep.memory_request ?? "-"} / ${dep.memory_limit ?? "-"}` : "-"}</Field>
              </>
            )}
            <Field label={t("ingressHost")} mono>{dep.ingress_host}</Field>
            <Field label={t("rollout")} mono>{rolloutSummary(dep.runtime)}</Field>
            <Field label={t("createdBy")}>{dep.created_by ?? "-"}</Field>
            <Field label={t("createdAt")}>{fmt(dep.created_at)}</Field>
          </div>
          {dep.serving_mode !== "pd" && !["candidate", "retired"].includes(dep.validation_state ?? "") && (
          <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2">
            <Field label={t("probeReadiness")} mono>{probeSummary(dep.probes?.readiness ?? null, READINESS_DEFAULTS)}</Field>
            <Field label={t("probeLiveness")} mono>
              {dep.probes?.liveness == null ? t("probeOff") : probeSummary(dep.probes.liveness, LIVENESS_DEFAULTS)}
            </Field>
            <Field label={t("probeStartup")} mono>
              {dep.probes?.startup == null ? t("probeOff") : probeSummary(dep.probes.startup, STARTUP_DEFAULTS)}
            </Field>
          </div>
          )}
          {(() => {
            if (dep.serving_mode === "pd") return null;
            const configured = configuredEngineFlags(dep.engine, dep.engine_args, dep.vllm_extra_args);
            const flags = [...configured, ...accessLogFilterArgs(dep.engine, dep.runtime, configured)];
            return flags.length > 0 ? (
              <div className="mt-4 space-y-1">
                <div className="text-xs text-muted-foreground">{t("extraArgs")}</div>
                <code className="block rounded-md border bg-muted/40 p-2 text-xs font-mono">{flags.join(" ")}</code>
              </div>
            ) : null;
          })()}
        </div>
      </details>

      <MountedStorages dep={dep} />

      {/* llm-d routers that select this deployment's pods */}
      <Card>
        <CardHeader><CardTitle className="text-base">{t("llmdSection")}</CardTitle></CardHeader>
        <CardContent>
          {dep.aggregated_router != null && (dep.router_apply_error || dep.router_stack?.status_message) && (
            <div role="status" className="mb-2 flex items-center gap-3 text-sm">
              <span>{dep.router_apply_error || dep.router_stack?.status_message}</span>
              <Button variant="outline" size="sm" disabled={retryRouter.isPending || ["candidate", "retired"].includes(dep.validation_state ?? "")}
                onClick={() => retryRouter.mutate(undefined, { onError: (e) => toast.error(e.message) })}>{common("retry")}</Button>
            </div>
          )}
          {!dep.llmd_stacks || dep.llmd_stacks.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("llmdNone")}</p>
          ) : (
            <div className="space-y-2">
              {dep.llmd_stacks.map((s) => (
                <Link key={s.id} href={`/admin/llmd/${s.id}`} className="flex flex-wrap items-center gap-2 rounded-md border p-3 text-sm hover:bg-muted/50">
                  <Badge variant="outline">llm-d</Badge>
                  <span className="font-medium">{s.name}</span>
                  {s.namespace && <span className="font-mono text-xs text-muted-foreground">{s.namespace}</span>}
                  {s.health_status && (
                    <Badge variant={s.health_status === "Healthy" ? "default" : "secondary"}>{s.health_status}</Badge>
                  )}
                  {s.sync_status && <Badge variant="secondary">{s.sync_status}</Badge>}
                  <code className="ml-auto text-[11px] text-muted-foreground">
                    {Object.entries(s.selector).map(([k, v]) => `${k}=${v}`).join(",")}
                  </code>
                </Link>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Events timeline */}
      <Card>
        <CardHeader><CardTitle className="text-base">{t("eventsSection")}</CardTitle></CardHeader>
        <CardContent>
          {!events ? (
            <div className="flex justify-center py-6"><Loader2 className="size-5 animate-spin text-muted-foreground" /></div>
          ) : events.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("noEvents")}</p>
          ) : (
            <ol className="space-y-3">
              {events.map((e: ModelDeploymentEvent) => (
                <li key={e.id} className="flex gap-3">
                  <span className={`mt-1.5 size-2 shrink-0 rounded-full ${sevColor(e.severity)}`} />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2 text-sm">
                      <span className="font-medium">{e.event_type}</span>
                      {e.from_status && e.to_status && (
                        <span className="text-xs text-muted-foreground font-mono">{e.from_status} → {e.to_status}</span>
                      )}
                      <span className="ml-auto text-xs text-muted-foreground">{fmt(e.created_at)}</span>
                    </div>
                    {e.message && <p className="text-xs text-muted-foreground mt-0.5 break-words">{e.message}</p>}
                  </div>
                </li>
              ))}
            </ol>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
