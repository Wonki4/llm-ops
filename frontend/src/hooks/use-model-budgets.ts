"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api";
import type { AppliedBudgetsOfMonth, ModelBudget } from "@/lib/model-budgets";
import type { RateLimitPage, RateLimitScope, RateLimitSubject } from "@/lib/model-rate-limits";

const KEY = "model-budgets";
const ADMIN = "/api/admin/model-budgets";

export type BudgetInput = RateLimitSubject & { model: string; scope: RateLimitScope; budget: number | null };

/** The budgets of one model, or over all models for `*`. */
export function useModelBudgets(model: string) {
  return useQuery({
    queryKey: [KEY, "model", model],
    queryFn: () => apiFetch<{ budgets: ModelBudget[] }>(`${ADMIN}?model=${encodeURIComponent(model)}`).then((r) => r.budgets),
  });
}

export function useAppliedBudgets(page: RateLimitPage) {
  const query =
    page.teamId !== undefined
      ? `team_id=${encodeURIComponent(page.teamId)}`
      : `user_id=${encodeURIComponent(page.userId)}`;
  return useQuery({
    queryKey: [KEY, "applied", query],
    queryFn: () => apiFetch<AppliedBudgetsOfMonth>(`${ADMIN}/applied?${query}`),
  });
}

/** The budgets of the signed-in user's personal keys and of each key, or with a team those of the team and the user in it. */
export function useMyBudgets(teamId?: string) {
  const query = teamId ? `?team_id=${encodeURIComponent(teamId)}` : "";
  return useQuery({
    queryKey: [KEY, "mine", query],
    queryFn: () => apiFetch<AppliedBudgetsOfMonth>(`/api/me/model-budgets${query}`),
  });
}

export function useSaveBudget() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: BudgetInput) => apiFetch<ModelBudget | null>(ADMIN, { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: [KEY] }),
  });
}

export function useDeleteBudget() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => apiFetch<{ deleted: boolean }>(`${ADMIN}/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: [KEY] }),
  });
}
