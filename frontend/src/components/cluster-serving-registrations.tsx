"use client";

import { useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { Loader2, RefreshCw } from "lucide-react";
import { toast } from "sonner";

import {
  useExternalServings, useModelDeployments, useReregisterDeployment, useUnregisterExternalServing,
  type ExternalServing,
} from "@/hooks/use-api";
import type { ModelDeployment } from "@/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ExternalServingRegisterDialog } from "@/components/external-serving-register-dialog";
import { LitellmRegistrationCard } from "@/components/litellm-registration-card";

/** The name callers use for a portal deployment in LiteLLM. */
const callName = (dep: ModelDeployment) => dep.litellm_model_name || dep.model_name;
/** Validation candidates and retired attempts are never registered. */
const registrable = (dep: ModelDeployment) => !["candidate", "retired"].includes(dep.validation_state ?? "");
const place = (clusterName: string | null | undefined, namespace: string) => `${clusterName ?? "default"} / ${namespace}`;

/**
 * Model detail, connections tab: how this model's cluster servings are registered
 * in LiteLLM. Portal deployments get the rename / re-register card (also while a
 * registration is still pending or failed); registered external servings can be
 * unregistered.
 */
export function ModelServingRegistrations({ modelName }: { modelName: string }) {
  const t = useTranslations("portalModels");
  const deployments = useModelDeployments();
  const externals = useExternalServings();
  const unregister = useUnregisterExternalServing();
  const deps = (deployments.data ?? []).filter(d => registrable(d) && callName(d) === modelName);
  const servings = (externals.data?.servings ?? []).filter(s => s.registration?.model_name === modelName);
  if (!deps.length && !servings.length) return null;
  return <section className="space-y-3" data-testid="model-serving-registrations">
    <h2 className="font-semibold">{t("servingRegistrations")}</h2>
    <p className="text-sm text-muted-foreground">{t("servingRegistrationsHint")}</p>
    {deps.map(dep => <div key={dep.id} className="space-y-1">
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <Link className="font-medium underline" href={`/admin/deployments/${dep.id}`}>{dep.model_name}</Link>
        <Badge variant="outline">{dep.status}</Badge>
        {!dep.litellm_model_id && <Badge variant="outline" className="text-amber-600">{t("notRegistered")}</Badge>}
      </p>
      <LitellmRegistrationCard dep={dep} />
    </div>)}
    {servings.map(s => <div key={s.registration!.id} className="flex flex-wrap items-center gap-3 rounded-md border p-3 text-sm">
      <span className="font-medium">{s.deployment_name}</span>
      <Badge variant="outline">{t("externalServing")}</Badge>
      <span className="font-mono text-xs text-muted-foreground">{place(s.cluster_name, s.namespace)}</span>
      <Button
        className="ml-auto" variant="outline" size="sm" disabled={unregister.isPending}
        onClick={() => {
          if (!window.confirm(t("unregisterConfirm", { name: s.deployment_name }))) return;
          unregister.mutate(s.registration!.id, { onError: e => toast.error(e instanceof Error ? e.message : String(e)) });
        }}
      >{t("unregisterServing")}</Button>
    </div>)}
  </section>;
}

function PendingDeploymentRow({ dep }: { dep: ModelDeployment }) {
  const t = useTranslations("portalModels");
  const reregister = useReregisterDeployment(dep.id);
  const ready = dep.status === "Ready";
  return <TableRow>
    <TableCell>
      <Link className="font-medium underline" href={`/admin/deployments/${dep.id}`}>{dep.model_name}</Link>
      <p className="font-mono text-xs text-muted-foreground">{callName(dep)}</p>
    </TableCell>
    <TableCell><Badge variant="outline">{t("portalDeployment")}</Badge></TableCell>
    <TableCell>{dep.status}</TableCell>
    <TableCell className="font-mono text-xs">{place(dep.cluster_id, dep.namespace)}</TableCell>
    <TableCell>
      {ready ? <Button
        variant="outline" size="sm" disabled={reregister.isPending}
        onClick={() => reregister.mutate(undefined, {
          onSuccess: () => toast.success(t("registerRequested")),
          onError: e => toast.error(e instanceof Error ? e.message : String(e)),
        })}
      >
        {reregister.isPending ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
        {t("registerNow")}
      </Button> : <span className="text-xs text-muted-foreground">{t("registersWhenReady")}</span>}
    </TableCell>
  </TableRow>;
}

/**
 * Model list: cluster servings LiteLLM does not know yet. Portal deployments are
 * registered automatically once Ready, so one that stays here failed to register;
 * discovered external servings are registered by hand.
 */
export function UnregisteredServings() {
  const t = useTranslations("portalModels");
  const deployments = useModelDeployments();
  const externals = useExternalServings();
  const [target, setTarget] = useState<ExternalServing | null>(null);
  const deps = (deployments.data ?? []).filter(d => registrable(d) && !d.litellm_model_id);
  const servings = (externals.data?.servings ?? []).filter(s => !s.registration);
  const error = deployments.error ?? externals.error;
  if (!error && !deps.length && !servings.length) return null;
  return <section className="space-y-3 rounded-lg border p-4" data-testid="unregistered-servings">
    <h2 className="font-semibold">{t("unregisteredServings")} ({deps.length + servings.length})</h2>
    <p className="text-sm text-muted-foreground">{t("unregisteredServingsHint")}</p>
    {error && <p role="alert" className="text-sm text-destructive">{error.message}</p>}
    {(!!deps.length || !!servings.length) && <Table>
      <TableHeader><TableRow>
        {["servingName", "servingKind", "status", "location", "actions"].map(k => <TableHead key={k}>{t(k)}</TableHead>)}
      </TableRow></TableHeader>
      <TableBody>
        {deps.map(dep => <PendingDeploymentRow key={dep.id} dep={dep} />)}
        {servings.map(s => <TableRow key={`${s.cluster_id}/${s.namespace}/${s.deployment_name}`}>
          <TableCell className="font-medium">{s.deployment_name}</TableCell>
          <TableCell><Badge variant="outline">{t("externalServing")}</Badge></TableCell>
          <TableCell>{s.status}</TableCell>
          <TableCell className="font-mono text-xs">{place(s.cluster_name, s.namespace)}</TableCell>
          <TableCell><Button variant="outline" size="sm" onClick={() => setTarget(s)}>{t("registerNow")}</Button></TableCell>
        </TableRow>)}
      </TableBody>
    </Table>}
    <ExternalServingRegisterDialog serving={target} onClose={() => setTarget(null)} />
  </section>;
}
