"use client";

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { LIMITS } from "@/hooks/use-subject-limits";
import { apiFetch } from "@/lib/api";
import { runSequential, type BulkProgress } from "@/lib/bulk-review";
import type { AskedRequest, MyPersonalRequests, PersonalRequest, RequestsAsked } from "@/lib/personal-budget-requests";

const PATH = "/api/personal-budget-requests";
const REQUESTS = { queryKey: ["personal-budget-requests"] };

/** The requests of the signed-in user, and whether and up to what amount they can send one. */
export function useMyPersonalRequests() {
  return useQuery({ queryKey: [...REQUESTS.queryKey, "mine"], queryFn: () => apiFetch<MyPersonalRequests>(`${PATH}/mine`) });
}

export function useAskForBudget(onSent: () => void) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { budget: number; once: boolean; message: string }) => apiFetch<PersonalRequest>(PATH, { method: "POST", body: JSON.stringify(body) }),
    onSuccess: onSent,
    // Refused is also what was sent from another window.
    onSettled: () => qc.invalidateQueries(REQUESTS),
  });
}

/** `onCancelled` is called before the button that cancelled it is gone. */
export function useCancelRequest(onCancelled: () => void) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => apiFetch<PersonalRequest>(`${PATH}/${id}`, { method: "DELETE" }),
    onSuccess: onCancelled,
    onSettled: () => qc.invalidateQueries(REQUESTS),
  });
}

/** Those of everyone. Only a super user may read them. */
export function usePersonalRequests({ status, search, page }: RequestsAsked, pageSize: number) {
  const path = `${PATH}?${new URLSearchParams({ ...(status && { status }), search, page: String(page), page_size: String(pageSize) })}`;
  return useQuery({ queryKey: [...REQUESTS.queryKey, path], queryFn: () => apiFetch<{ total: number; waiting: number; items: AskedRequest[] }>(path), placeholderData: keepPreviousData });
}

/** What the same person asked for before. */
export function useEarlierRequests(id: string) {
  return useQuery({ queryKey: [...REQUESTS.queryKey, "history", id], queryFn: () => apiFetch<{ requests: PersonalRequest[] }>(`${PATH}/${id}/history`).then((x) => x.requests) });
}

export type Answer = "approve" | "reject";

/** Budgets change with an approval. A refusal says that somebody else was faster, or that something changed. */
function useRefresh() {
  const qc = useQueryClient();
  return () => Promise.all([REQUESTS, LIMITS, { queryKey: ["model-budgets"] }].map((x) => qc.invalidateQueries(x)));
}

const send = (id: string, answer: Answer, body: object) => apiFetch<PersonalRequest>(`${PATH}/${id}/${answer}`, { method: "POST", body: JSON.stringify(body) });

export function useAnswerRequest(id: string, onAnswered: (answer: Answer) => void) {
  const refresh = useRefresh();
  return useMutation({
    mutationFn: ({ answer, ...body }: { answer: Answer; budget?: number; once?: boolean; comment?: string }) => send(id, answer, body),
    onSuccess: (_, { answer }) => onAnswered(answer),
    onSettled: refresh,
  });
}

/** Each just as it was asked for, one after the other. */
export function useAnswerMany() {
  const refresh = useRefresh();
  return async (answer: Answer, ids: string[], comment: string, onProgress: (progress: BulkProgress) => void) => {
    const body = comment ? { comment } : {};
    try {
      return await runSequential(ids, (id) => send(id, answer, body).then(() => undefined), onProgress);
    } finally {
      refresh();
    }
  };
}
