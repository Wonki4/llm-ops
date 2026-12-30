"use client";

import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "@/lib/api";
import type { Board } from "@/lib/model-board";

/** A backend from before the board does not know its address. */
export const isUnknownAddress = (error: Error | null) => (error as { status?: number } | null)?.status === 404;

/** The worker reads once a minute, so asking more often shows nothing new, but for the very first time. */
export function useModelBoard(enabled: boolean) {
  return useQuery({
    queryKey: ["model-board"],
    queryFn: () => apiFetch<Board>("/api/admin/serving/board"),
    enabled,
    refetchInterval: ({ state }) => (state.data?.late.some((source) => !source.seen_at && !source.error) ? 5_000 : 60_000),
    retry: (failures, error) => !isUnknownAddress(error) && failures < 1,
  });
}
