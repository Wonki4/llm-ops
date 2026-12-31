"use client";

import { DeploymentCapacityCard } from "@/components/deployment-capacity";
import { DeleteDeploymentDialog, StopPodsDialog } from "@/components/deployment-confirm";
import { LiveChangesCard } from "@/components/deployment-live-changes";
import { KVObservations } from "@/components/kv-observations";
import { PageTabs, usePageTab } from "@/components/page-tabs";
import { Suspense, useState } from "react";
import { useParams, useRouter } from "next/navigation";
import { ServingRoleView, TeamDeploymentDetail } from "@/components/team-serving";
import Link from "next/link";
import { ArrowLeft, Loader2, RefreshCw, ScrollText, Trash2, Server, AlertTriangle } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";
import { deploymentProblems, isValidationAttempt } from "@/lib/deployment-detail";
import { stopsPods } from "@/lib/deployment-effects";
import { useLocaleTag, parseServerDate } from "@/lib/locale";
import { accessLogFilterArgs, configuredEngineFlags } from "@/lib/serving-engines";
import { type PdRole, PD_ROLES, PD_VLLM_PORT, effectiveRole, roleLaunchArgs } from "@/lib/pd-serving";

import {
  useDeploymentManifests,
  useModelDeployment,
  useModelDeploymentEvents,
  useScaleDeployment,
  useDeleteModelDeployment,
} from "@/hooks/use-api";
import type { ModelDeployment, ModelDeploymentEvent, ProbeDefaults, ProbeSpec } from "@/types";
import { DeploymentStatusBadge, ToneBadge, useStateName } from "@/components/state-badge";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { DeploymentRouterCard } from "@/components/deployment-router-card";
import { ManifestYamlView } from "@/components/manifest-yaml-view";
import { LIVENESS_DEFAULTS, READINESS_DEFAULTS, STARTUP_DEFAULTS, rolloutSummary } from "@/components/pool-config-cards";

function Field({ label, children, mono }: { label: string; children: React.ReactNode; mono?: boolean }) {
  return (
    <div className="space-y-1">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className={`text-sm ${mono ? "font-mono [overflow-wrap:anywhere]" : ""}`}>{children}</div>
    </div>
  );
}

function ReplicaForm({ dep, role, desired, name }: { dep: ModelDeployment; role?: PdRole; desired: number; name: string }) {
  const t = useTranslations("adminDeployments");
  const [draft, setDraft] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const scale = useScaleDeployment(dep.id, role);
  const value = draft ?? String(desired);
  const replicas = Number(value);
  const valid = /^\d+$/.test(value) && Number.isInteger(replicas) && replicas <= 2147483647;
  const disabled = scale.isPending || !valid || replicas === desired;

  const apply = () => scale.mutate(replicas, {
    onSuccess: () => {
      setDraft(null);
      toast.success(t("replicasUpdated", { name, count: replicas }));
    },
    onError: (error) => toast.error(error.message),
  });

  return (
    <><form className="flex flex-wrap items-center gap-2" onSubmit={(event) => {
      event.preventDefault();
      if (disabled) return;
      if (stopsPods(desired, replicas)) setStopping(true);
      else apply();
    }}>
      <label className="flex items-center gap-2 text-xs text-muted-foreground">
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
    {stopping && <StopPodsDialog dep={dep} pool={role && name} onClose={() => setStopping(false)}
      onConfirm={() => { setStopping(false); apply(); }} />}</>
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
    <Card id="storages" className="scroll-mt-20 gap-4 py-5" data-testid="deployment-storages">
      <CardHeader className="flex flex-row items-center gap-2 space-y-0">
        <CardTitle className="text-base">{ts("volumes")}</CardTitle>
        {(dep.storage_stale?.length ?? 0) > 0 && <ToneBadge tone="attention">{ts("stale")}</ToneBadge>}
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
            {dep.storage_stale?.includes(s.storage_id) && <span className="text-amber-600" aria-hidden>●</span>}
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
    <Card className="min-w-0 gap-4 py-5">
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

/** What needs attention, above the tabs so that every tab shows it. */
function Problems({ dep }: { dep: ModelDeployment }) {
  const t = useTranslations("adminDeployments");
  const problems = deploymentProblems(dep);
  if (!problems.length) return null;
  const to = (tab: Tab, part: string) => `/admin/deployments/${dep.id}?tab=${tab}#${part}`;
  const links = {
    router: { href: to("overview", "router"), label: t("seeRouter") },
    live: { href: to("overview", "live-changes"), label: t("seeLiveChanges") },
    storage: { href: to("settings", "storages"), label: t("seeSettings") },
  };
  return (
    <ul aria-label={t("problems")} className="space-y-2 rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-sm" data-testid="deployment-problems">
      {problems.map((problem) => {
        const link = problem.kind in links ? links[problem.kind as keyof typeof links] : null;
        return (
          <li key={problem.kind} className="flex items-start gap-2" data-kind={problem.kind}>
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-amber-500" />
            <span className="flex min-w-0 flex-1 flex-wrap justify-between gap-x-4">
              <span className="min-w-0 [overflow-wrap:anywhere]">
                {problem.kind === "status" ? problem.message
                  : problem.kind === "routerWaiting" ? t("pdRouterWaiting", { reason: problem.message })
                  : t(PROBLEM_TEXT[problem.kind])}
              </span>
              {link && <Link href={link.href} className="shrink-0 text-primary underline-offset-4 hover:underline">{link.label}</Link>}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

const PROBLEM_TEXT = { router: "problemRouter", noRouter: "pdRouterNone", live: "problemLiveChanges", storage: "problemStorage" } as const;

/** How many replicas are ready and how many are wanted, for the deployment or for each of its two pools. */
function Replicas({ dep }: { dep: ModelDeployment }) {
  const t = useTranslations("adminDeployments");
  const localeTag = useLocaleTag();
  const fixed = isValidationAttempt(dep);
  // The time is written when something about the deployment changes, not on every look at the cluster.
  const changed = dep.last_synced_at && (
    <span className="text-xs text-muted-foreground sm:ml-auto">
      {t("lastChanged")} {parseServerDate(dep.last_synced_at).toLocaleString(localeTag)}
    </span>
  );
  if (dep.serving_mode !== "pd") return (
    <Card className="py-5" data-testid="deployment-replicas">
      <CardContent className="flex flex-wrap items-center gap-x-6 gap-y-3">
        <CardTitle className="text-base">{t("replicas")}</CardTitle>
        <span className="flex items-baseline gap-2">
          <span className="text-2xl font-bold tabular-nums">{dep.ready_replicas} / {dep.replicas}</span>
          <span className="text-sm text-muted-foreground">{t("replicasReady")}</span>
        </span>
        {!fixed && <ReplicaForm dep={dep} desired={dep.replicas} name={dep.model_name} />}
        {changed}
      </CardContent>
    </Card>
  );
  return (
    <Card className="gap-4 py-5" data-testid="deployment-replicas">
      <CardHeader className="flex flex-row flex-wrap items-center gap-2">
        <CardTitle className="text-base">{t("replicas")}</CardTitle>
        {changed}
      </CardHeader>
      <CardContent className="grid grid-cols-1 gap-4 md:grid-cols-2">
        {PD_ROLES.map((role) => {
          const st = dep.pd_status?.[role];
          const wanted = effectiveRole(dep, dep.pd_config?.[role]).replicas ?? 1;
          const name = t(role === "prefill" ? "pdPrefill" : "pdDecode");
          return (
            <div key={role} className="space-y-3 rounded-md border p-3" data-testid={`pd-role-${role}`}>
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{name}</span>
                {st?.status && <DeploymentStatusBadge status={st.status} />}
                <span className="ml-auto text-2xl font-bold tabular-nums">{st ? `${st.ready} / ${st.desired}` : `– / ${wanted}`}</span>
              </div>
              {!fixed && <ReplicaForm dep={dep} role={role} desired={wanted} name={name} />}
              {st?.message && !dep.status_message?.includes(st.message) && <p className="text-xs text-muted-foreground">{st.message}</p>}
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}

function Overview({ dep }: { dep: ModelDeployment }) {
  const t = useTranslations("adminDeployments");
  const attempt = isValidationAttempt(dep);
  return (
    <div className="space-y-5">
      <Replicas dep={dep} />
      <LiveChangesCard dep={dep} />
      {!attempt && <DeploymentCapacityCard deploymentId={dep.id} />}
      <DeploymentRouterCard dep={dep} />
      <KVObservations rows={dep.kv_observations} />
      {!attempt && (
        <p className="text-sm text-muted-foreground">
          {t("modelManagementHint")}{" "}
          <Link
            className="text-primary hover:underline" data-testid="model-management-link"
            href={`/admin/models/detail/${(dep.litellm_model_name || dep.model_name).split("/").map(encodeURIComponent).join("/")}?tab=connections`}
          >{t("modelManagementLink")}</Link>
        </p>
      )}
    </div>
  );
}

/** What one of the two pools is started with, after the shared settings are folded in. */
function PoolSettings({ dep, role }: { dep: ModelDeployment; role: PdRole }) {
  const t = useTranslations("adminDeployments");
  const eff = effectiveRole(dep, dep.pd_config?.[role]);
  const cpu = eff.cpu_request || eff.cpu_limit ? `CPU ${eff.cpu_request ?? "-"} / ${eff.cpu_limit ?? "-"}` : null;
  const mem = eff.memory_request || eff.memory_limit ? `Mem ${eff.memory_request ?? "-"} / ${eff.memory_limit ?? "-"}` : null;
  return (
    <Card className="min-w-0 gap-4 py-5" data-testid={`pd-settings-${role}`}>
      <CardHeader className="flex flex-row flex-wrap items-center gap-2">
        <CardTitle className="text-base">{t(role === "prefill" ? "pdPrefill" : "pdDecode")}</CardTitle>
        <span className="ml-auto font-mono text-xs text-muted-foreground">{t("pdPort")} {PD_VLLM_PORT[role]}</span>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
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
        <LaunchArgs label={t("pdLaunchArgs")} args={roleLaunchArgs(dep, role)} />
      </CardContent>
    </Card>
  );
}

function LaunchArgs({ label, args }: { label: string; args: string[] }) {
  return (
    <div className="space-y-1">
      <div className="text-xs text-muted-foreground">{label}</div>
      <code className="block whitespace-pre-wrap [overflow-wrap:anywhere] rounded-md border bg-muted/40 p-2 text-xs font-mono">{args.join(" ")}</code>
    </div>
  );
}

function Settings({ dep }: { dep: ModelDeployment }) {
  const t = useTranslations("adminDeployments");
  const localeTag = useLocaleTag();
  const pd = dep.serving_mode === "pd";
  const single = !pd && !isValidationAttempt(dep);
  const configured = configuredEngineFlags(dep.engine, dep.engine_args, dep.vllm_extra_args);
  const flags = pd ? [] : [...configured, ...accessLogFilterArgs(dep.engine, dep.runtime, configured)];
  return (
    <div className="space-y-5">
      <Card className="gap-4 py-5" data-testid="deployment-settings">
        <CardHeader><CardTitle className="text-base">{t("configSection")}</CardTitle></CardHeader>
        <CardContent className="space-y-4">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {single && (
              <>
                <Field label={t("modelPath")} mono>{dep.model_path}</Field>
                <Field label={t("colImage")} mono>{dep.image}</Field>
              </>
            )}
            <Field label={t("colNamespace")} mono>{dep.namespace}</Field>
            <Field label={t("cluster")} mono>{dep.cluster_id || t("portalDefault")}</Field>
            {single && (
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
            <Field label={t("serviceIp")} mono>{dep.service_cluster_ip || "-"}</Field>
            <Field label={t("ingressHost")} mono>{dep.ingress_host}</Field>
            {pd && dep.pd_config?.router?.ingress_class && <Field label={t("pdIngressClass")} mono>{dep.pd_config.router.ingress_class}</Field>}
            <Field label={t("rollout")} mono>{rolloutSummary(dep.runtime)}</Field>
            <Field label={t("createdBy")}>{dep.created_by ?? "-"}</Field>
            <Field label={t("createdAt")}>{dep.created_at ? parseServerDate(dep.created_at).toLocaleString(localeTag) : "-"}</Field>
          </div>
          {single && (
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <Field label={t("probeReadiness")} mono>{probeSummary(dep.probes?.readiness ?? null, READINESS_DEFAULTS)}</Field>
              <Field label={t("probeLiveness")} mono>
                {dep.probes?.liveness == null ? t("probeOff") : probeSummary(dep.probes.liveness, LIVENESS_DEFAULTS)}
              </Field>
              <Field label={t("probeStartup")} mono>
                {dep.probes?.startup == null ? t("probeOff") : probeSummary(dep.probes.startup, STARTUP_DEFAULTS)}
              </Field>
            </div>
          )}
          {flags.length > 0 && <LaunchArgs label={t("extraArgs")} args={flags} />}
        </CardContent>
      </Card>
      {pd && <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">{PD_ROLES.map((role) => <PoolSettings key={role} dep={dep} role={role} />)}</div>}
      <MountedStorages dep={dep} />
    </div>
  );
}

function Events({ id }: { id: string }) {
  const t = useTranslations("adminDeployments");
  const localeTag = useLocaleTag();
  const stateName = useStateName("deployment");
  const { data: events } = useModelDeploymentEvents(id);
  return (
    <Card className="gap-4 py-5">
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
                  <div className="flex flex-wrap items-center gap-x-2 text-sm">
                    <span className="font-medium">{e.event_type}</span>
                    {e.from_status && e.to_status && (
                      <span className="text-xs text-muted-foreground" title={`${e.from_status} → ${e.to_status}`}>{stateName(e.from_status)} → {stateName(e.to_status)}</span>
                    )}
                    <span className="ml-auto text-xs text-muted-foreground">{e.created_at ? parseServerDate(e.created_at).toLocaleString(localeTag) : "-"}</span>
                  </div>
                  {e.message && <p className="text-xs text-muted-foreground mt-0.5 break-words">{e.message}</p>}
                </div>
              </li>
            ))}
          </ol>
        )}
      </CardContent>
    </Card>
  );
}

const TABS = ["overview", "settings", "yaml", "events"] as const;
type Tab = (typeof TABS)[number];

function Spinner() {
  return <div className="flex justify-center py-16"><Loader2 className="size-6 animate-spin text-muted-foreground" /></div>;
}

export default function DeploymentDetailPage() {
  const { id } = useParams<{ id: string }>();
  return (
    <ServingRoleView member={<TeamDeploymentDetail id={id} />}>
      <Suspense fallback={<Spinner />}><AdminDeploymentDetail /></Suspense>
    </ServingRoleView>
  );
}

function AdminDeploymentDetail() {
  const t = useTranslations("adminDeployments");
  const tv = useTranslations("recipeValidation");
  const params = useParams();
  const router = useRouter();
  const id = String(params.id);
  const [tab] = usePageTab(TABS, "overview");

  const { data: dep, isLoading } = useModelDeployment(id);
  const deleteMut = useDeleteModelDeployment();
  const [deleting, setDeleting] = useState(false);

  const handleDelete = () => {
    if (!dep) return;
    deleteMut.mutate(dep.id, {
      onSuccess: () => { toast.success(t("deleteSuccess")); router.push("/admin/deployments"); },
    });
  };

  if (isLoading) return <Spinner />;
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

  const attempt = isValidationAttempt(dep);
  const labels: Record<Tab, string> = {
    overview: t("tabOverview"), settings: t("configSection"), yaml: "YAML", events: t("eventsSection"),
  };

  return (
    <div className="space-y-5">
      <div className="space-y-3">
        <Link href="/admin/deployments" className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="size-4" />{t("backToList")}
        </Link>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <Server className="size-5 shrink-0" />
            <h1 className="text-2xl font-bold [overflow-wrap:anywhere]">{dep.model_name}</h1>
            {dep.validation_id && <Link className="text-sm underline" href={`/admin/benchmarks/validations/${dep.validation_id}`}>{tv("parentJob")}</Link>}
            <DeploymentStatusBadge status={dep.status} />
            <Badge variant="secondary" className="font-mono text-[10px] uppercase">{dep.engine}</Badge>
            {dep.serving_mode === "pd" && <Badge variant="outline" className="text-[10px]" data-testid="pd-badge">{t("pdBadge")}</Badge>}
            {dep.gpu_type && <Badge variant="outline" className="font-mono text-[10px]">{dep.gpu_type}</Badge>}
            {dep.recipe_id && (
              <Badge asChild variant="outline" className="gap-1">
                <Link href={`/admin/recipes/${dep.recipe_id}`} title={t("recipeLinkedHint")}>
                  <ScrollText className="size-3" />{dep.recipe_name ?? t("recipeLabel")}
                </Link>
              </Badge>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {!attempt && <Button asChild variant="outline" size="sm" data-testid="reapply-button">
              <Link href={`/admin/deployments/${dep.id}/reapply`}>
                <RefreshCw className="size-3.5" />{t("reapplyButton")}
              </Link>
            </Button>}
            <Button asChild variant="outline" size="sm">
              <Link href={`/admin/recipes/new?from=deployment&id=${dep.id}`}>
                <ScrollText className="size-3.5" />{t("saveAsRecipe")}
              </Link>
            </Button>
            <Button variant="outline" size="sm" className="text-destructive hover:text-destructive" onClick={() => { deleteMut.reset(); setDeleting(true); }} disabled={deleteMut.isPending || attempt}>
              {deleteMut.isPending ? <Loader2 className="size-3.5 animate-spin" /> : <Trash2 className="size-3.5" />}{t("deleteButton")}
            </Button>
            {deleting && <DeleteDeploymentDialog dep={dep} pending={deleteMut.isPending || deleteMut.isSuccess} error={deleteMut.error}
              onConfirm={handleDelete} onClose={() => setDeleting(false)} />}
          </div>
        </div>
        <Problems dep={dep} />
      </div>

      <PageTabs label={dep.model_name} active={tab}
        tabs={TABS.map((value) => ({ id: value, label: labels[value], href: `/admin/deployments/${dep.id}?tab=${value}` }))} />
      {tab === "overview" && <Overview dep={dep} />}
      {tab === "settings" && <Settings dep={dep} />}
      {/* Read from the cluster, so only when this tab is opened. */}
      {tab === "yaml" && <DeploymentYaml key={dep.id} id={dep.id} />}
      {tab === "events" && <Events id={dep.id} />}
    </div>
  );
}
