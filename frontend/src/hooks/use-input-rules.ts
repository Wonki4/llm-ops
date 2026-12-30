"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api";
import type { Caution, InputRules, Steps } from "@/lib/input-rules";

const KEY = "input-rules";
const url = (model: string, action = "") => `/api/admin/input-rules${action}?${new URLSearchParams({ model })}`;

export function useInputRules(model: string) {
  return useQuery({ queryKey: [KEY, model], queryFn: () => apiFetch<InputRules>(url(model)) });
}

/** For the list of models. */
export function useModelsWithInputRule() {
  return useQuery({ queryKey: [KEY], queryFn: () => apiFetch<{ models: string[] }>("/api/admin/input-rules/models").then((r) => r.models) });
}

/** What to mind about a rule before it is saved. */
export function useCheckInputRule(model: string) {
  return useMutation({
    mutationFn: (steps: Steps) => apiFetch<{ cautions: Caution[] }>(url(model, "/check"), { method: "POST", body: JSON.stringify(steps) }),
  });
}

/** null removes the rule. `seen` is when the rule that was changed was saved: another one is not written over. */
export function useSaveInputRule(model: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (steps: (Steps & { seen: string | null }) | null) =>
      apiFetch<InputRules>(url(model), steps ? { method: "PUT", body: JSON.stringify(steps) } : { method: "DELETE" }),
    onSuccess: (now) => {
      qc.setQueryData([KEY, model], now);
      // The pages of the other models say which rules call them, and the users' page who answers.
      qc.invalidateQueries({ queryKey: [KEY] });
      qc.invalidateQueries({ queryKey: ["model-summary", model] });
    },
    onError: () => qc.invalidateQueries({ queryKey: [KEY, model] }),
  });
}
