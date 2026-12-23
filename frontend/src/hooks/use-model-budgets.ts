"use client";

import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api";
import type { AppliedBudgetsOfMonth } from "@/lib/model-budgets";

/** The budgets of the signed-in user's personal keys and of each key, or with a team those of the team and the user in it. */
export function useMyBudgets(teamId?: string) {
  const query = teamId ? `?team_id=${encodeURIComponent(teamId)}` : "";
  return useQuery({
    queryKey: ["model-budgets", "mine", query],
    queryFn: () => apiFetch<AppliedBudgetsOfMonth>(`/api/me/model-budgets${query}`),
  });
}
