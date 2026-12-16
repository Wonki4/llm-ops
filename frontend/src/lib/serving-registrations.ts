import type { ModelDeployment } from "@/types";
import type { ExternalRegistrationWithoutServing } from "@/hooks/use-api";

/** Where a deployment stands with its LiteLLM registration. */
export type RegistrationState = "none" | "requested" | "registered";

type Deployment = Pick<ModelDeployment, "model_name" | "litellm_model_name" | "validation_state">;

/** The name callers use for a portal deployment in LiteLLM. */
export const callName = (dep: Pick<ModelDeployment, "model_name" | "litellm_model_name">) =>
  dep.litellm_model_name || dep.model_name;

/** Validation candidates and retired attempts are never registered. */
export const registrable = (dep: Pick<ModelDeployment, "validation_state">) =>
  !["candidate", "retired"].includes(dep.validation_state ?? "");

/** Deployments a person could still register: registrable and not yet `registered`. */
export const unregisteredDeployments = <T extends Deployment & Pick<ModelDeployment, "registration_state">>(deps: T[]): T[] =>
  deps.filter(d => registrable(d) && d.registration_state !== "registered");

/** Message key for a pending request: waiting for Ready, or Ready and being retried. Null when nothing is requested. */
export const pendingNote = (
  dep: Pick<ModelDeployment, "registration_state" | "status">,
): "requestedWaiting" | "requestedRetrying" | null => {
  if (dep.registration_state !== "requested") return null;
  return dep.status === "Ready" ? "requestedRetrying" : "requestedWaiting";
};

/** A registration in LiteLLM whose serving is gone or could not be checked. */
export interface RegistrationRow {
  kind: "deployment" | "external";
  id: string;
  callName: string;
  servingName: string;
  cluster: string;
  namespace: string;
  state: "missing" | "not_found" | "unknown";
}

/** Registered portal deployments whose serving is Missing, then external records, each in input order. */
export function orphanRows(
  deps: (Deployment & Pick<ModelDeployment, "id" | "status" | "registration_state" | "cluster_id" | "namespace">)[],
  orphans: ExternalRegistrationWithoutServing[],
): RegistrationRow[] {
  const fromDeployments = deps
    .filter(d => registrable(d) && d.registration_state === "registered" && d.status === "Missing")
    .map((d): RegistrationRow => ({
      kind: "deployment", id: d.id, callName: callName(d), servingName: d.model_name,
      cluster: d.cluster_id ?? "default", namespace: d.namespace, state: "missing",
    }));
  const external = orphans.map((o): RegistrationRow => ({
    kind: "external", id: o.registration.id, callName: o.registration.model_name, servingName: o.deployment_name,
    cluster: o.cluster_name, namespace: o.namespace, state: o.state,
  }));
  return [...fromDeployments, ...external];
}
