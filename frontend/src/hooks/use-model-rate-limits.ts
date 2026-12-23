"use client";

import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api";
import type { AppliedRateLimit } from "@/lib/model-rate-limits";

export function useMyRateLimits() {
  return useQuery({
    queryKey: ["model-rate-limits", "mine"],
    queryFn: () => apiFetch<{ limits: AppliedRateLimit[] }>("/api/me/model-rate-limits").then((r) => r.limits),
  });
}
