"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api";
import type { Basis, ModelCapacity, Rates, WhatIf } from "@/lib/model-capacity";

const KEY = "model-capacity";
const URL = "/api/admin/model-capacity";

/** Without a target the backend takes the one that is saved. */
export function useModelCapacity(model: string, days: number, target: number | null) {
  const query = new URLSearchParams({ model, days: String(days), ...(target && { first_token: String(target) }) });
  return useQuery({
    queryKey: [KEY, model, days, target],
    queryFn: () => apiFetch<ModelCapacity>(`${URL}?${query}`),
    placeholderData: keepPreviousData,
  });
}

/** What the limits in the path would have refused. null asks nothing. */
export function useWhatIf(path: string | null) {
  return useQuery({
    queryKey: ["model-capacity-what-if", path],
    queryFn: () => apiFetch<WhatIf>(path as string),
    enabled: path !== null,
    placeholderData: keepPreviousData,
  });
}

export function useSaveCapacity(model: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (values: Rates & { first_token: number; deployment: string | null; basis: Basis }) =>
      apiFetch<Pick<ModelCapacity, "names" | "stored">>(`${URL}?${new URLSearchParams({ model })}`, { method: "PUT", body: JSON.stringify(values) }),
    onSuccess: ({ names, stored }) => {
      // The form shows what is saved at once. The rest of the page follows.
      qc.setQueriesData<ModelCapacity>({ queryKey: [KEY] }, (old) => old && (old.names.some((name) => names.includes(name)) ? { ...old, stored } : old));
      qc.invalidateQueries({ queryKey: [KEY] });
    },
  });
}
