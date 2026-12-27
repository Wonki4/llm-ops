import type { CapacityScaling } from "@/types";

/** A key of the `deploymentCapacity` messages with its values. */
type Message = [key: string, values: Record<string, string | number>];

const POOLS = { prefill: "Prefill", decode: "Decode" } as const;

/** At which replica counts the rates were measured, and at which the deployment runs now. */
export function countsMessage({ measured, current }: CapacityScaling): Message {
  if ("aggregated" in measured) return ["countsReplicas", { measured: measured.aggregated, current: current.aggregated }];
  return ["countsPools", {
    measuredPrefill: measured.prefill, measuredDecode: measured.decode, prefill: current.prefill, decode: current.decode,
  }];
}

/** What the scaled rates assume beyond multiplying by the replicas. */
export function scalingNotes({ limiting, affinity, discount_percent, factor }: CapacityScaling): Message[] {
  const notes: Message[] = [];
  if (limiting) notes.push(["ratioChanged", { pool: POOLS[limiting], factor: Math.round(factor * 100) / 100 }]);
  if (discount_percent > 0) notes.push([factor > 1 ? "scaledDiscount" : "growthDiscounted", { percent: discount_percent }]);
  else if (!affinity && factor > 1) notes.push(["scaledNoAffinity", {}]);
  return notes;
}

/** One run can be the measurement of several deployments. */
export const baselineKey = (b: { id: string; deployment_id: string }) => `${b.id}/${b.deployment_id}`;
