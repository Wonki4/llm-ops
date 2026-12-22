"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api";
import type { AppliedRateLimit, RateLimitPage, RateLimitRule, RateLimitScope, RateLimitSubject } from "@/lib/model-rate-limits";

const KEY = "model-rate-limits";
const ADMIN = "/api/admin/model-rate-limits";

/** A per-model limit LiteLLM still enforces itself. */
export interface LitellmModelLimit {
  scope: "key" | "team";
  subject: string;
  name: string | null;
  owner: string | null;
  rpm: number | null;
  tpm: number | null;
}

export type RateLimitInput = RateLimitSubject & {
  model: string;
  scope: RateLimitScope;
  rpm: number | null;
  tpm: number | null;
};

export function useModelRateLimits(model: string) {
  return useQuery({
    queryKey: [KEY, "model", model],
    queryFn: () =>
      apiFetch<{ rules: RateLimitRule[]; litellm: LitellmModelLimit[] }>(`${ADMIN}?model=${encodeURIComponent(model)}`),
  });
}

export function useAppliedRateLimits(page: RateLimitPage) {
  const query =
    page.teamId !== undefined
      ? `team_id=${encodeURIComponent(page.teamId)}`
      : `user_id=${encodeURIComponent(page.userId)}`;
  return useQuery({
    queryKey: [KEY, "applied", query],
    queryFn: () => apiFetch<{ limits: AppliedRateLimit[] }>(`${ADMIN}/applied?${query}`).then((r) => r.limits),
  });
}

export function useMyRateLimits() {
  return useQuery({
    queryKey: [KEY, "mine"],
    queryFn: () => apiFetch<{ limits: AppliedRateLimit[] }>("/api/me/model-rate-limits").then((r) => r.limits),
  });
}

export function useSaveRateLimit() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: RateLimitInput) =>
      apiFetch<RateLimitRule | null>(ADMIN, { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: [KEY] }),
  });
}

export function useDeleteRateLimit() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => apiFetch<{ deleted: boolean }>(`${ADMIN}/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: [KEY] }),
  });
}
