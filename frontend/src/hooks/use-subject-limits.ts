"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api";
import type { RateLimitScope } from "@/lib/model-rate-limits";
import type { LimitChange, LimitsTable, OwnMember, OwnSubject } from "@/lib/subject-limits";

const KEY = "subject-limits";

/** For what changes budgets or limits elsewhere. */
export const LIMITS = { queryKey: [KEY] };

/** The budgets and limits of one subject. The path names it, and whoever may read it. */
export function useLimitsTable(path: string) {
  return useQuery({ queryKey: [KEY, path], queryFn: () => apiFetch<LimitsTable>(path) });
}

/** The members of a team with values of their own. */
export function useOwnMembers(teamId: string, search: string, page: number, pageSize: number) {
  const path = `/api/teams/${teamId}/limits/members?${new URLSearchParams({ search, page: String(page), page_size: String(pageSize) })}`;
  return useQuery({ queryKey: [KEY, path], queryFn: () => apiFetch<{ total: number; items: OwnMember[] }>(path), placeholderData: keepPreviousData });
}

/** Everyone of one kind whom a change of the defaults does not reach. */
export function useOwnSubjects(scope: RateLimitScope, search: string, page: number, pageSize: number) {
  const path = `/api/admin/limits/own?${new URLSearchParams({ scope, search, page: String(page), page_size: String(pageSize) })}`;
  return useQuery({ queryKey: [KEY, path], queryFn: () => apiFetch<{ total: number; items: OwnSubject[] }>(path), placeholderData: keepPreviousData });
}

/** `onSaved` is called also when the table is gone by then, as for someone who moves into the list of members. */
export function useSaveLimits(path: string, onSaved: () => void) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (rows: LimitChange[]) => apiFetch<LimitsTable>(path, { method: "PUT", body: JSON.stringify({ rows }) }),
    onSuccess: (table) => {
      qc.setQueryData([KEY, path], table);
      onSaved();
      // Members' tables, lists and LiteLLM's numbers elsewhere on the page may follow from this one.
      return qc.invalidateQueries({ predicate: (query) => query.queryKey[1] !== path });
    },
  });
}
