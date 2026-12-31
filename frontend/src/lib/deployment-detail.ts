import type { LinkedLlmdStack, ModelDeployment } from "@/types";

/** What keeps a deployment from serving as it should. The kinds are the ends of the message keys. */
export type DeploymentProblem =
  | { kind: "status" | "routerWaiting"; message: string }
  | { kind: "router" | "noRouter" | "live" | "storage" };

/** A deployment of a recipe validation: the validation runs it, so nobody scales, registers or changes it by hand. */
export const isValidationAttempt = (dep: Pick<ModelDeployment, "validation_state">): boolean =>
  ["candidate", "retired"].includes(dep.validation_state ?? "");

/** What is wrong with the deployment's own router: applying it failed, or Argo CD reports a fault. */
export const routerFault = (dep: Pick<ModelDeployment, "router_apply_error" | "router_stack">): string | null =>
  dep.router_apply_error || dep.router_stack?.status_message || null;

export function deploymentProblems(dep: ModelDeployment): DeploymentProblem[] {
  const problems: DeploymentProblem[] = [];
  const router = dep.pd_status?.router;
  // The status message repeats the wait for the router. Zero replicas are what someone asked for.
  if (router?.ready === false && router.reason) problems.push({ kind: "routerWaiting", message: router.reason });
  else if (dep.status_message && dep.status !== "Stopped") problems.push({ kind: "status", message: dep.status_message });
  if (routerFault(dep)) problems.push({ kind: "router" });
  if (dep.serving_mode === "pd" && !dep.router_stack && !isValidationAttempt(dep)) problems.push({ kind: "noRouter" });
  if (dep.live_changes) problems.push({ kind: "live" });
  if (dep.storage_stale?.length) problems.push({ kind: "storage" });
  return problems;
}

/** Routers that send requests to this deployment's pods without being its own. */
export const otherRouters = (dep: Pick<ModelDeployment, "llmd_stacks" | "router_stack_id">): LinkedLlmdStack[] =>
  (dep.llmd_stacks ?? []).filter((stack) => stack.id !== dep.router_stack_id);
