"use client";

import { useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import {
  useExternalServings, useModelDeployments, useUnregisterDeployment, useUnregisterExternalServing,
  type ExternalServing,
} from "@/hooks/use-api";
import type { ModelDeployment } from "@/types";
import { DeploymentStatusBadge, ToneBadge } from "@/components/state-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ExternalServingRegisterDialog } from "@/components/external-serving-register-dialog";
import { DeploymentRegisterDialog } from "@/components/deployment-register-dialog";
import { LitellmRegistrationCard } from "@/components/litellm-registration-card";
import {
  callName, orphanRows, pendingNote, registrable, unregisteredDeployments, type RegistrationRow,
} from "@/lib/serving-registrations";

const place = (clusterName: string | null | undefined, namespace: string) => `${clusterName ?? "default"} / ${namespace}`;
const STATE_LABEL = { missing: "stateMissing", not_found: "stateNotFound", unknown: "stateUnknown" } as const;
const showError = (e: unknown) => toast.error(e instanceof Error ? e.message : String(e));

/** Unregisters a registration whose serving is gone, after a confirm (a stronger one when the cluster could not be checked). */
function UnregisterRowButton({ row }: { row: RegistrationRow }) {
  const t = useTranslations("portalModels");
  const unregisterDeployment = useUnregisterDeployment(row.id);
  const unregisterExternal = useUnregisterExternalServing();
  return <Button
    variant="outline" size="sm" disabled={unregisterDeployment.isPending || unregisterExternal.isPending}
    onClick={() => {
      if (!window.confirm(t(row.state === "unknown" ? "unregisterUnknownConfirm" : "unregisterConfirm", { name: row.callName }))) return;
      if (row.kind === "deployment") unregisterDeployment.mutate(undefined, { onError: showError });
      else unregisterExternal.mutate(row.id, { onError: showError });
    }}
  >{t("unregisterServing")}</Button>;
}

/**
 * Model detail, connections tab: how this model's cluster servings are registered
 * in LiteLLM. Portal deployments get the rename / re-register / unregister card (also while a
 * registration is still pending); registered external servings and registrations whose serving
 * is gone can be unregistered.
 */
export function ModelServingRegistrations({ modelName }: { modelName: string }) {
  const t = useTranslations("portalModels");
  const deployments = useModelDeployments();
  const externals = useExternalServings();
  const unregister = useUnregisterExternalServing();
  const deps = (deployments.data ?? []).filter(d => registrable(d) && callName(d) === modelName);
  const servings = (externals.data?.servings ?? []).filter(s => s.registration?.model_name === modelName);
  const orphans = orphanRows(
    [], (externals.data?.registrations_without_serving ?? []).filter(o => o.registration.model_name === modelName),
  );
  if (!deps.length && !servings.length && !orphans.length) return null;
  return <section className="space-y-3" data-testid="model-serving-registrations">
    <h2 className="font-semibold">{t("servingRegistrations")}</h2>
    <p className="text-sm text-muted-foreground">{t("servingRegistrationsHint")}</p>
    {deps.map(dep => {
      const note = pendingNote(dep);
      return <div key={dep.id} className="space-y-1">
        <p className="flex flex-wrap items-center gap-2 text-sm">
          <Link className="font-medium underline" href={`/admin/deployments/${dep.id}`}>{dep.model_name}</Link>
          <DeploymentStatusBadge status={dep.status} />
          {dep.registration_state === "none" && <ToneBadge tone="attention">{t("notRegistered")}</ToneBadge>}
          {note && <span className="text-xs text-muted-foreground">{t(note)}</span>}
        </p>
        <LitellmRegistrationCard dep={dep} />
      </div>;
    })}
    {servings.map(s => <div key={s.registration!.id} className="flex flex-wrap items-center gap-3 rounded-md border p-3 text-sm">
      <span className="font-medium">{s.deployment_name}</span>
      <Badge variant="outline">{t("externalServing")}</Badge>
      <span className="font-mono text-xs text-muted-foreground">{place(s.cluster_name, s.namespace)}</span>
      <Button
        className="ml-auto" variant="outline" size="sm" disabled={unregister.isPending}
        onClick={() => {
          if (!window.confirm(t("unregisterConfirm", { name: s.deployment_name }))) return;
          unregister.mutate(s.registration!.id, { onError: showError });
        }}
      >{t("unregisterServing")}</Button>
    </div>)}
    {orphans.map(row => <div key={`${row.kind}/${row.id}`} className="flex flex-wrap items-center gap-3 rounded-md border p-3 text-sm">
      <span className="font-medium">{row.servingName}</span>
      <ToneBadge tone="attention">{t(STATE_LABEL[row.state])}</ToneBadge>
      <span className="font-mono text-xs text-muted-foreground">{place(row.cluster, row.namespace)}</span>
      <span className="ml-auto"><UnregisterRowButton row={row} /></span>
    </div>)}
  </section>;
}

/** A portal deployment not registered yet: Register, or the pending request with a way to cancel it. */
function UnregisteredDeploymentRow({ dep, onRegister }: { dep: ModelDeployment; onRegister: (dep: ModelDeployment) => void }) {
  const t = useTranslations("portalModels");
  const unregister = useUnregisterDeployment(dep.id);
  const note = pendingNote(dep);
  return <TableRow>
    <TableCell>
      <Link className="font-medium underline" href={`/admin/deployments/${dep.id}`}>{dep.model_name}</Link>
      <p className="font-mono text-xs text-muted-foreground">{callName(dep)}</p>
    </TableCell>
    <TableCell><Badge variant="outline">{t("portalDeployment")}</Badge></TableCell>
    <TableCell><DeploymentStatusBadge status={dep.status} /></TableCell>
    <TableCell className="font-mono text-xs">{place(dep.cluster_id, dep.namespace)}</TableCell>
    <TableCell>
      {note ? <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs text-muted-foreground">{t(note)}</span>
        <Button
          variant="outline" size="sm" disabled={unregister.isPending} data-testid="registration-cancel"
          onClick={() => unregister.mutate(undefined, { onError: showError })}
        >{t("cancelRequest")}</Button>
      </div> : <Button variant="outline" size="sm" onClick={() => onRegister(dep)}>{t("registerNow")}</Button>}
    </TableCell>
  </TableRow>;
}

/**
 * Model list: cluster servings LiteLLM does not know yet. Nothing registers by itself:
 * a person registers a portal deployment (choosing its call name) or an external serving here.
 * A deployment whose registration was requested stays listed until it registers.
 */
export function UnregisteredServings() {
  const t = useTranslations("portalModels");
  const deployments = useModelDeployments();
  const externals = useExternalServings();
  const [target, setTarget] = useState<ExternalServing | null>(null);
  const [deploymentTarget, setDeploymentTarget] = useState<ModelDeployment | null>(null);
  const deps = unregisteredDeployments(deployments.data ?? []);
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
        {deps.map(dep => <UnregisteredDeploymentRow key={dep.id} dep={dep} onRegister={setDeploymentTarget} />)}
        {servings.map(s => <TableRow key={`${s.cluster_id}/${s.namespace}/${s.deployment_name}`}>
          <TableCell className="font-medium">{s.deployment_name}</TableCell>
          <TableCell><Badge variant="outline">{t("externalServing")}</Badge></TableCell>
          <TableCell><DeploymentStatusBadge status={s.status} /></TableCell>
          <TableCell className="font-mono text-xs">{place(s.cluster_name, s.namespace)}</TableCell>
          <TableCell><Button variant="outline" size="sm" onClick={() => setTarget(s)}>{t("registerNow")}</Button></TableCell>
        </TableRow>)}
      </TableBody>
    </Table>}
    <ExternalServingRegisterDialog serving={target} onClose={() => setTarget(null)} />
    <DeploymentRegisterDialog dep={deploymentTarget} onClose={() => setDeploymentTarget(null)} />
  </section>;
}

/** Model list: LiteLLM registrations whose serving is gone or could not be checked; requests still reach them. */
export function RegistrationsWithoutServing() {
  const t = useTranslations("portalModels");
  const deployments = useModelDeployments();
  const externals = useExternalServings();
  const rows = orphanRows(deployments.data ?? [], externals.data?.registrations_without_serving ?? []);
  if (!rows.length) return null;
  return <section className="space-y-3 rounded-lg border p-4" data-testid="registrations-without-serving">
    <h2 className="font-semibold">{t("registrationsWithoutServing")} ({rows.length})</h2>
    <p className="text-sm text-muted-foreground">{t("registrationsWithoutServingHint")}</p>
    <Table>
      <TableHeader><TableRow>
        {["callNameColumn", "servingName", "servingKind", "location", "registrationState", "actions"].map(k => <TableHead key={k}>{t(k)}</TableHead>)}
      </TableRow></TableHeader>
      <TableBody>
        {rows.map(row => <TableRow key={`${row.kind}/${row.id}`}>
          <TableCell className="font-mono text-xs">{row.callName}</TableCell>
          <TableCell className="font-medium">{row.servingName}</TableCell>
          <TableCell><Badge variant="outline">{t(row.kind === "deployment" ? "portalDeployment" : "externalServing")}</Badge></TableCell>
          <TableCell className="font-mono text-xs">{place(row.cluster, row.namespace)}</TableCell>
          <TableCell><ToneBadge tone="attention">{t(STATE_LABEL[row.state])}</ToneBadge></TableCell>
          <TableCell><UnregisterRowButton row={row} /></TableCell>
        </TableRow>)}
      </TableBody>
    </Table>
  </section>;
}
