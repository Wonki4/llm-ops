"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api";
import type { RateLimitScope } from "@/lib/model-rate-limits";
import type { PersonalKeyRates } from "@/lib/personal-key-rates";
import type { PeopleAsked, PeopleCounts, PersonRow } from "@/lib/people-limits";
import type { LimitChange, LimitsTable, OwnMember, OwnSubject, RaiseChange } from "@/lib/subject-limits";

const KEY = "subject-limits";

/** For what changes budgets or limits elsewhere. */
export const LIMITS = { queryKey: [KEY] };

/** The budgets and limits of one subject. The path names it, and whoever may read it.
 *
 *  `fresh` asks for them again even when they were read a moment ago. `isFetchedAfterMount` says when they are there. */
export function useLimitsTable(path: string, fresh = false) {
  return useQuery({ queryKey: [KEY, path], queryFn: () => apiFetch<LimitsTable>(path), ...(fresh && { refetchOnMount: "always" as const }) });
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

/** Everyone with personal keys, or a part of them. */
export function usePeople({ state, group, search, page }: PeopleAsked, pageSize: number) {
  const path = `/api/admin/limits/people?${new URLSearchParams({ ...(state && { state }), group, search, page: String(page), page_size: String(pageSize) })}`;
  return useQuery({ queryKey: [KEY, path], queryFn: () => apiFetch<{ total: number; items: PersonRow[] }>(path), placeholderData: keepPreviousData });
}

export function usePeopleCounts() {
  const path = "/api/admin/limits/people/summary";
  return useQuery({ queryKey: [KEY, path], queryFn: () => apiFetch<PeopleCounts>(path) });
}

const PERSONAL_KEYS = "/api/admin/limits/personal-keys";

/** Who counts TPM and RPM of personal keys, and the keys that LiteLLM has other values for. */
export function usePersonalKeyRates(page: number, pageSize: number) {
  const path = `${PERSONAL_KEYS}?${new URLSearchParams({ page: String(page), page_size: String(pageSize) })}`;
  return useQuery({ queryKey: [KEY, path], queryFn: () => apiFetch<PersonalKeyRates>(path), placeholderData: keepPreviousData });
}

/** `onDone` gets whether only the gateway counts from now on. */
export function useCountPersonalKeys(onDone: (onlyGateway: boolean) => void) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (onlyGateway: boolean) => apiFetch<PersonalKeyRates>(PERSONAL_KEYS, { method: onlyGateway ? "PUT" : "DELETE" }),
    onSuccess: (_, onlyGateway) => onDone(onlyGateway),
    // Also when it stopped half way, to show what is left. New keys say what they get by the settings.
    onSettled: () => Promise.all([qc.invalidateQueries(LIMITS), qc.invalidateQueries({ queryKey: ["portal-settings"] })]),
  });
}

/** The table of what was saved, for all that shows it. */
function useShowSaved(path: string) {
  const qc = useQueryClient();
  return (table: LimitsTable) => {
    qc.setQueryData([KEY, path], table);
    // Members' tables, lists and LiteLLM's numbers elsewhere on the page may follow from this one.
    return qc.invalidateQueries({ predicate: (query) => query.queryKey[1] !== path });
  };
}

/** `onSaved` is called also when the table is gone by then, as for someone who moves into the list of members. */
export function useSaveLimits(path: string, onSaved: () => void) {
  const show = useShowSaved(path);
  return useMutation({
    mutationFn: (rows: LimitChange[]) => apiFetch<LimitsTable>(path, { method: "PUT", body: JSON.stringify({ rows }) }),
    onSuccess: (table) => {
      onSaved();
      return show(table);
    },
  });
}

/** More for a person until the period of each budget ends. */
export function useSaveRaise(path: string, onSaved: () => void) {
  const show = useShowSaved(path);
  return useMutation({
    mutationFn: (rows: RaiseChange[]) => apiFetch<LimitsTable>(`${path}/raise`, { method: "PUT", body: JSON.stringify({ rows }) }),
    onSuccess: (table) => {
      onSaved();
      return show(table);
    },
  });
}

/** `onEnded` is called before the new table shows: the button that ended it is gone with the raise. */
export function useEndRaise(path: string, onEnded: () => void) {
  const show = useShowSaved(path);
  return useMutation({
    mutationFn: (model: string) => apiFetch<LimitsTable>(`${path}/raise?${new URLSearchParams({ model })}`, { method: "DELETE" }),
    onSuccess: (table) => {
      onEnded();
      return show(table);
    },
  });
}
