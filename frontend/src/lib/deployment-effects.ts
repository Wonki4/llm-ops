import type { RegistrationState } from "@/lib/serving-registrations";

/** What goes away together with a deployment. The names are the ends of the message keys. */
export type Lost = "Pods" | "Registration" | "Router";

export function lostWith(dep: { registration_state: RegistrationState; router_stack_created?: boolean }): Lost[] {
  return [
    "Pods",
    ...(dep.registration_state === "registered" ? (["Registration"] as const) : []),
    ...(dep.router_stack_created ? (["Router"] as const) : []),
  ];
}

/** Fewer replicas are still a deployment that answers. None is not. */
export const stopsPods = (from: number, to: number): boolean => from > 0 && to === 0;
