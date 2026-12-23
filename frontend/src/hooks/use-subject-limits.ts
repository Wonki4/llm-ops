"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api";
import type { LimitChange, LimitsTable } from "@/lib/subject-limits";

const KEY = "subject-limits";

/** The budgets and limits of one subject. The path names it, and whoever may read it. */
export function useLimitsTable(path: string) {
  return useQuery({ queryKey: [KEY, path], queryFn: () => apiFetch<LimitsTable>(path) });
}

export function useSaveLimits(path: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (rows: LimitChange[]) => apiFetch<LimitsTable>(path, { method: "PUT", body: JSON.stringify({ rows }) }),
    onSuccess: (table) => {
      qc.setQueryData([KEY, path], table);
      // Members' tables, lists and LiteLLM's numbers elsewhere on the page may follow from this one.
      return qc.invalidateQueries({ predicate: (query) => query.queryKey[1] !== path });
    },
  });
}
