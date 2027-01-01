"use client";

import { keepPreviousData, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { appendLatencySample, latencyKey, retiredLatencySamples, type LatencyMetric, type LatencySample, type LatencyTarget } from "@/lib/model-latency";
import type { Steps } from "@/lib/input-rules";
import type { PdRole } from "@/lib/pd-serving";
import { scopeQuery, type ScopedItem, type ServingScope } from "@/lib/serving-scope";
import { apiFetch } from "@/lib/api";
import type { PricesPerMillion, SavedPrices } from "@/lib/registration-prices";
import type { RegistrationState } from "@/lib/serving-registrations";
import { runSequential } from "@/lib/bulk-review";
import { LIMITS } from "@/hooks/use-subject-limits";
import type { TeamSpend } from "@/lib/team-budgets";
import type { BulkItemResult, BulkProgress } from "@/lib/bulk-review";
import type {
  User,
  Team,
  DiscoverTeam,
  TeamDetail,
  TeamMembersResponse,
  TeamUsageResponse,
  ApiKey,
  ModelWithCatalog,
  ModelCatalog,
  ModelStatusHistory,
  ModelStatusHistorySummary,
  TeamJoinRequest,
  CreateKeyRequest,
  CreateJoinRequestBody,
  CreateBudgetRequestBody,
  ReviewRequestBody,
  CreateModelCatalogRequest,
  UpdateModelCatalogRequest,
  BudgetListResponse,
  BudgetDetails,
  AdminUserListResponse,
  AdminUserDetail,
  AdminUsageResponse,
  AdminUsageDailyResponse,
  UsageByKeyResponse,
  PersonalUsageResponse,
  Announcement,
  CreateAnnouncementRequest,
  UpdateAnnouncementRequest,
  BenchmarkRun,
  BenchmarkListResponse,
  BenchmarkModelGroup,
  CreateBenchmarkRequest,
  DeploymentCapacity,
  DeploymentCapacityEstimate,
  ModelDeployment,
  ModelDeploymentEvent,
  ManifestPreview,
  K8sClusterSummary,
  ClusterTestResult,
  LlmdStackSummary,
  LlmdAppliedResponse,
  MemberBudgetBoost,
  GpuNodesResponse,
  GpuProfile,
  GpuProfileInput,
  GpuProfilesResponse,
  GpuTypeOption,
  Storage,
  StorageDetail,
  StorageInput,
  StorageBinding,
  StorageBindingInput,
  PvcPhase,
  ClusterPvc,
  StorageResolution,
  RecipeDiff,
  RecipeDraftResponse,
  ServingRecipe,
  CapacityScenario,
  RecipeDefaultTarget,
  RecipeMeasuredThroughput,
  SavedRecipeCapacity,
  SavedRecipeThroughput,
  ThroughputScenario,
  ServingRecipeCreateBody,
  ServingRecipeInput,
  ServingRecipePreview,
  ServingRecipePreviewBody,
  LlmdRelease,
  LlmdReleaseInput,
  LlmdFeatureSet,
  RouterRenderBody,
  RouterRenderResult,
  ConvertRouterBody,
  CreateDeploymentBody,
  PersonalAccess,
  PersonalAccessBody,
  AccessGroupList,
  AccessGroupMember,
  AccessGroupGrantResult,
  AccessGroupRevokeResult,
  DefaultGroupPreview,
  ModelPersonalUser,
  PeoplePage,
} from "@/types";

// ─── Query Keys ──────────────────────────────────────────────

export const queryKeys = {
  me: ["me"] as const,
  myTeams: ["teams", "mine"] as const,
  myTeamSpend: ["teams", "mine", "spend"] as const,
  teamDetail: (teamId: string) => ["teams", teamId] as const,
  discoverTeams: ["teams", "discover"] as const,
  myKeys: (teamId?: string) => ["keys", { teamId }] as const,
  joinRequests: (teamId?: string, status?: string, mineOnly?: boolean) =>
    ["join-requests", { teamId, status, mineOnly }] as const,
  models: ["models"] as const,
  modelCatalog: ["models", "catalog"] as const,
  modelStatusHistory: (catalogId: string) => ["models", "catalog", catalogId, "history"] as const,
  allStatusHistory: (filters?: Record<string, string>) => ["models", "catalog", "all-history", filters ?? {}] as const,
  historySummary: (filters?: Record<string, string>) => ["models", "catalog", "history-summary", filters ?? {}] as const,
  teamMembers: (
    teamId: string,
    page: number,
    pageSize: number,
    search: string,
    sortBy: string,
    sortDir: string,
  ) => ["teams", teamId, "members", { page, pageSize, search, sortBy, sortDir }] as const,
  teamUsage: (
    teamId: string,
    startDate: string,
    endDate: string,
    granularity: string,
    sortBy: string,
    sortDir: string,
  ) => ["teams", teamId, "usage", { startDate, endDate, granularity, sortBy, sortDir }] as const,
};

// ─── User ────────────────────────────────────────────────────

export function useMe() {
  return useQuery({
    queryKey: queryKeys.me,
    queryFn: () => apiFetch<User>("/api/me"),
  });
}

// ─── Teams ───────────────────────────────────────────────────

export function useMyTeams() {
  return useQuery({
    queryKey: queryKeys.myTeams,
    queryFn: () => apiFetch<{ teams: Team[] }>("/api/teams").then((r) => r.teams),
  });
}

/** What was spent in each of them, by team. */
export function useMyTeamSpend() {
  return useQuery({
    queryKey: queryKeys.myTeamSpend,
    queryFn: () => apiFetch<{ teams: TeamSpend[] }>("/api/teams/budgets").then((r) => new Map(r.teams.map((x) => [x.team_id, x]))),
  });
}

export function useTeamDetail(teamId: string) {
  return useQuery({
    queryKey: queryKeys.teamDetail(teamId),
    queryFn: () => apiFetch<TeamDetail>(`/api/teams/${teamId}`),
    enabled: !!teamId,
  });
}

export function useTeamMembers(
  teamId: string,
  page: number,
  pageSize: number,
  search: string,
  sortBy: "user_id" | "spend" | "budget" | "key_count" = "user_id",
  sortDir: "asc" | "desc" = "asc",
  enabled: boolean = true,
) {
  const params = new URLSearchParams();
  params.set("page", String(page));
  params.set("page_size", String(pageSize));
  if (search) params.set("search", search);
  params.set("sort_by", sortBy);
  params.set("sort_dir", sortDir);

  return useQuery({
    queryKey: queryKeys.teamMembers(teamId, page, pageSize, search, sortBy, sortDir),
    queryFn: () =>
      apiFetch<TeamMembersResponse>(`/api/teams/${teamId}/members?${params.toString()}`),
    enabled: enabled && !!teamId,
  });
}

export function useTeamUsage(
  teamId: string,
  startDate: string,
  endDate: string,
  granularity: "day" | "month" = "day",
  sortBy: "user_id" | "total_tokens" | "api_requests" | "spend" = "spend",
  sortDir: "asc" | "desc" = "desc",
  enabled: boolean = true,
) {
  const params = new URLSearchParams();
  params.set("start_date", startDate);
  params.set("end_date", endDate);
  params.set("granularity", granularity);
  params.set("sort_by", sortBy);
  params.set("sort_dir", sortDir);

  return useQuery({
    queryKey: queryKeys.teamUsage(teamId, startDate, endDate, granularity, sortBy, sortDir),
    queryFn: () =>
      apiFetch<TeamUsageResponse>(`/api/teams/${teamId}/usage?${params.toString()}`),
    enabled: enabled && !!teamId && !!startDate && !!endDate,
  });
}

/** One team member's usage within the team, per key then per model group. */
export function useTeamMemberUsageByKey(
  teamId: string,
  userId: string,
  startDate: string,
  endDate: string,
) {
  const params = new URLSearchParams();
  params.set("start_date", startDate);
  params.set("end_date", endDate);

  return useQuery({
    queryKey: ["teams", teamId, "usage", "by-key", userId, { startDate, endDate }] as const,
    queryFn: () =>
      apiFetch<UsageByKeyResponse>(
        `/api/teams/${teamId}/usage/${encodeURIComponent(userId)}/by-key?${params.toString()}`,
      ),
    enabled: !!teamId && !!userId && !!startDate && !!endDate,
  });
}

/** The caller's personal-key usage, per key then per model group (inclusive `YYYY-MM-DD` dates). */
export function usePersonalUsage(startDate: string, endDate: string) {
  const params = new URLSearchParams();
  params.set("start_date", startDate);
  params.set("end_date", endDate);

  return useQuery({
    queryKey: ["me", "personal-usage", { startDate, endDate }] as const,
    queryFn: () => apiFetch<PersonalUsageResponse>(`/api/me/personal-usage?${params.toString()}`),
    enabled: !!startDate && !!endDate,
  });
}

export function useTeamBudgetBoosts(
  teamId: string,
  status: "active" | "all" = "active",
  page = 1,
  pageSize = 50,
) {
  const qs = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
  if (status === "active") qs.set("status_filter", "active");
  return useQuery({
    queryKey: ["teams", teamId, "budget-boosts", { status, page, pageSize }],
    queryFn: () =>
      apiFetch<{ boosts: MemberBudgetBoost[]; total: number }>(
        `/api/teams/${teamId}/budget-boosts?${qs.toString()}`,
      ),
    enabled: !!teamId,
  });
}

export function useCreateBudgetBoost() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      teamId,
      userId,
      max_budget,
      expires_at,
    }: {
      teamId: string;
      userId: string;
      max_budget: number;
      expires_at: string;
    }) =>
      apiFetch<MemberBudgetBoost>(`/api/teams/${teamId}/members/${userId}/budget-boost`, {
        method: "POST",
        body: JSON.stringify({ max_budget, expires_at }),
      }),
    onSuccess: (_d, v) => {
      qc.invalidateQueries({ queryKey: ["teams", v.teamId, "budget-boosts"] });
      qc.invalidateQueries({ queryKey: ["teams", v.teamId, "members"] });
      qc.invalidateQueries({ queryKey: queryKeys.teamDetail(v.teamId) });
      qc.invalidateQueries(LIMITS);
    },
  });
}

export function useCancelBudgetBoost() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ teamId, userId }: { teamId: string; userId: string }) =>
      apiFetch<MemberBudgetBoost>(`/api/teams/${teamId}/members/${userId}/budget-boost`, {
        method: "DELETE",
      }),
    onSuccess: (_d, v) => {
      qc.invalidateQueries({ queryKey: ["teams", v.teamId, "budget-boosts"] });
      qc.invalidateQueries({ queryKey: ["teams", v.teamId, "members"] });
      qc.invalidateQueries({ queryKey: queryKeys.teamDetail(v.teamId) });
      qc.invalidateQueries(LIMITS);
    },
  });
}

export function useRemoveTeamMember() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ teamId, userId }: { teamId: string; userId: string }) =>
      apiFetch<{ status: string }>(`/api/teams/${teamId}/members/${userId}`, {
        method: "DELETE",
      }),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({ queryKey: queryKeys.teamDetail(variables.teamId) });
      qc.invalidateQueries({ queryKey: ["teams", variables.teamId, "members"] });
      qc.invalidateQueries(LIMITS);
    },
  });
}

export function useChangeMemberRole() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ teamId, userId, role }: { teamId: string; userId: string; role: "admin" | "member" }) =>
      apiFetch<{ status: string }>(`/api/teams/${teamId}/members/role`, {
        method: "POST",
        body: JSON.stringify({ user_id: userId, role }),
      }),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({ queryKey: queryKeys.teamDetail(variables.teamId) });
      qc.invalidateQueries({ queryKey: ["teams", variables.teamId, "members"] });
    },
  });
}

export function useChangeMemberBudget() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ teamId, userId, maxBudget, tpmLimit, rpmLimit }: { teamId: string; userId: string; maxBudget: number; tpmLimit?: number | null; rpmLimit?: number | null }) =>
      apiFetch<{ status: string }>(`/api/teams/${teamId}/members/${userId}/budget`, {
        method: "PUT",
        body: JSON.stringify({ max_budget: maxBudget, tpm_limit: tpmLimit ?? null, rpm_limit: rpmLimit ?? null }),
      }),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({ queryKey: queryKeys.teamDetail(variables.teamId) });
      qc.invalidateQueries({ queryKey: ["teams", variables.teamId, "members"] });
      qc.invalidateQueries(LIMITS);
    },
  });
}

export function useSetMemberExpiry() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ teamId, userId, expiresAt }: { teamId: string; userId: string; expiresAt: string | null }) =>
      apiFetch<{ status: string }>(`/api/teams/${teamId}/members/${userId}/expiry`, {
        method: "PUT",
        body: JSON.stringify({ expires_at: expiresAt }),
      }),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({ queryKey: queryKeys.teamDetail(variables.teamId) });
      qc.invalidateQueries({ queryKey: ["teams", variables.teamId, "members"] });
    },
  });
}

export function useUpdateMemberKeyLimits() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      teamId,
      userId,
      token,
      tpmLimit,
      rpmLimit,
    }: {
      teamId: string;
      userId: string;
      token: string;
      tpmLimit: number | null;
      rpmLimit: number | null;
    }) =>
      apiFetch<{ status: string }>(
        `/api/teams/${teamId}/members/${userId}/keys/${token}/limits`,
        {
          method: "PATCH",
          body: JSON.stringify({ tpm_limit: tpmLimit, rpm_limit: rpmLimit }),
        },
      ),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({ queryKey: ["teams", variables.teamId, "members"] });
    },
  });
}

export function useUpdateTeamSettings() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ teamId, body }: { teamId: string; body: { membership_duration?: string | null; default_tpm_limit?: number | null; default_rpm_limit?: number | null; description?: string | null; budget_request_max_amount?: number | null; budget_request_allowed_days?: string[] | null } }) =>
      apiFetch<{ status: string }>(`/api/teams/${teamId}/settings`, {
        method: "PUT",
        body: JSON.stringify(body),
      }),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({ queryKey: queryKeys.teamDetail(variables.teamId) });
      qc.invalidateQueries({ queryKey: queryKeys.myTeams });
    },
  });
}

export function useDiscoverTeams() {
  return useQuery({
    queryKey: queryKeys.discoverTeams,
    queryFn: () =>
      apiFetch<{ teams: DiscoverTeam[] }>("/api/teams/discover").then((r) => r.teams),
  });
}

// ─── Keys ────────────────────────────────────────────────────

export function useMyKeys(teamId?: string) {
  const params = teamId ? `?team_id=${teamId}` : "";
  return useQuery({
    queryKey: queryKeys.myKeys(teamId),
    queryFn: () =>
      apiFetch<{ keys: ApiKey[] }>(`/api/keys${params}`).then((r) => r.keys),
  });
}

export function useCreateKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateKeyRequest) =>
      apiFetch<ApiKey>("/api/keys", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({ queryKey: queryKeys.myKeys(variables.team_id ?? undefined) });
      qc.invalidateQueries({ queryKey: queryKeys.myKeys() });
      // The card of the team says how many keys there are.
      qc.invalidateQueries({ queryKey: queryKeys.myTeamSpend });
    },
  });
}

export function useRevealKey() {
  return useMutation({
    mutationFn: (keyHash: string) =>
      apiFetch<{ key: string }>(`/api/keys/${keyHash}/reveal`),
  });
}

export function useDeleteKey() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (keyHash: string) =>
      apiFetch<{ deleted: boolean }>(`/api/keys/${keyHash}`, { method: "DELETE" }),
    onSuccess: () => {
      // /keys 페이지 (useMyKeys → queryKey ["keys", { teamId }])
      qc.invalidateQueries({ queryKey: ["keys"] });
      // 팀 상세 화면도 my_keys를 들고 있으니 같이 새로고침
      qc.invalidateQueries({ queryKey: ["teams"] });
    },
  });
}

// ─── Team Join Requests ──────────────────────────────────────

export function useJoinRequests(teamId?: string, status?: string, mineOnly?: boolean) {
  const params = new URLSearchParams();
  if (teamId) params.set("team_id", teamId);
  if (status) params.set("status_filter", status);
  if (mineOnly) params.set("mine_only", "true");
  const qs = params.toString() ? `?${params.toString()}` : "";

  return useQuery({
    queryKey: queryKeys.joinRequests(teamId, status, mineOnly),
    queryFn: () =>
      apiFetch<{ requests: TeamJoinRequest[] }>(`/api/team-requests${qs}`).then(
        (r) => r.requests,
      ),
  });
}

export function useCreateJoinRequest() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateJoinRequestBody) =>
      apiFetch<TeamJoinRequest>("/api/team-requests", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["join-requests"] });
      qc.invalidateQueries({ queryKey: queryKeys.discoverTeams });
    },
  });
}

export function useCreateBudgetRequest() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateBudgetRequestBody) =>
      apiFetch<TeamJoinRequest>("/api/team-requests/budget", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["join-requests"] });
    },
  });
}

export function useApproveRequest() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ requestId, body }: { requestId: string; body?: ReviewRequestBody }) =>
      apiFetch<{ status: string }>(`/api/team-requests/${requestId}/approve`, {
        method: "POST",
        body: JSON.stringify(body || {}),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["join-requests"] });
      qc.invalidateQueries(LIMITS);
    },
  });
}

export function useRejectRequest() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ requestId, body }: { requestId: string; body?: ReviewRequestBody }) =>
      apiFetch<{ status: string }>(`/api/team-requests/${requestId}/reject`, {
        method: "POST",
        body: JSON.stringify(body || {}),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["join-requests"] });
    },
  });
}

/**
 * Bulk approve/reject: re-calls the single-item endpoint once per id, strictly
 * serially (see runSequential), with one shared comment applied to every item.
 * Never rejects — each item's outcome is in the returned results. The list is
 * refetched exactly once, when the whole batch finishes.
 */
export function useBulkReview() {
  const qc = useQueryClient();
  const run = async (
    action: "approve" | "reject",
    ids: string[],
    comment: string | undefined,
    onProgress?: (p: BulkProgress) => void,
  ): Promise<BulkItemResult[]> => {
    const body = JSON.stringify(comment?.trim() ? { comment: comment.trim() } : {});
    try {
      return await runSequential(
        ids,
        (id) =>
          apiFetch<{ status: string }>(`/api/team-requests/${id}/${action}`, {
            method: "POST",
            body,
          }).then(() => undefined),
        onProgress,
      );
    } finally {
      qc.invalidateQueries({ queryKey: ["join-requests"] });
      qc.invalidateQueries(LIMITS);
    }
  };
  return { run };
}

/** Review context for the request-approval dialog: the requester's past
 * budget requests and boosts in the same team (newest first, 5 each). */
export function useRequesterHistory(requestId: string | null) {
  return useQuery({
    queryKey: ["requester-history", requestId],
    queryFn: () =>
      apiFetch<{ requests: TeamJoinRequest[]; boosts: MemberBudgetBoost[] }>(
        `/api/team-requests/${requestId}/requester-history`,
      ),
    enabled: !!requestId,
  });
}

// ─── Models ──────────────────────────────────────────────────

export function useModels(enabled = true) {
  return useQuery({
    queryKey: queryKeys.models,
    enabled,
    queryFn: () =>
      apiFetch<{ models: ModelWithCatalog[] }>("/api/models").then((r) => r.models),
  });
}

export function useTeamModelCatalog(teamId: string) {
  return useQuery({
    queryKey: [...queryKeys.models, "team", teamId],
    queryFn: () => apiFetch<{ models: ModelWithCatalog[]; referenced_access_groups: string[] }>(
      `/api/models?team_id=${encodeURIComponent(teamId)}`,
    ),
  });
}

export function useModelCatalog() {
  return useQuery({
    queryKey: queryKeys.modelCatalog,
    queryFn: () =>
      apiFetch<{ catalog: ModelCatalog[] }>("/api/models/catalog").then((r) => r.catalog),
  });
}

export function useModelStatusHistory(catalogId?: string) {
  return useQuery({
    queryKey: queryKeys.modelStatusHistory(catalogId ?? ""),
    queryFn: () =>
      apiFetch<{ history: ModelStatusHistory[] }>(`/api/models/catalog/${catalogId}/history`).then(
        (r) => r.history,
      ),
    enabled: !!catalogId,
  });
}

export interface AllHistoryFilters {
  model_name?: string;
  status_filter?: string;
  changed_by?: string;
  date_from?: string;
  date_to?: string;
  limit?: number;
  offset?: number;
}

export function useAllModelStatusHistory(filters: AllHistoryFilters = {}) {
  const params = new URLSearchParams();
  if (filters.model_name) params.set("model_name", filters.model_name);
  if (filters.status_filter) params.set("status_filter", filters.status_filter);
  if (filters.changed_by) params.set("changed_by", filters.changed_by);
  if (filters.date_from) params.set("date_from", filters.date_from);
  if (filters.date_to) params.set("date_to", filters.date_to);
  if (filters.limit) params.set("limit", String(filters.limit));
  if (filters.offset) params.set("offset", String(filters.offset));
  const qs = params.toString() ? `?${params.toString()}` : "";

  return useQuery({
    queryKey: queryKeys.allStatusHistory(Object.fromEntries(params)),
    queryFn: () =>
      apiFetch<{ history: ModelStatusHistory[]; total: number }>(
        `/api/models/catalog/history${qs}`,
      ),
  });
}

// ─── History Summary ────────────────────────────────────────

export interface HistorySummaryFilters {
  date_from?: string;
  date_to?: string;
  bucket?: "day" | "month";
  top_n?: number;
}

export function useModelStatusHistorySummary(filters: HistorySummaryFilters = {}) {
  const params = new URLSearchParams();
  if (filters.date_from) params.set("date_from", filters.date_from);
  if (filters.date_to) params.set("date_to", filters.date_to);
  if (filters.bucket) params.set("bucket", filters.bucket);
  if (filters.top_n) params.set("top_n", String(filters.top_n));
  const qs = params.toString() ? `?${params.toString()}` : "";

  return useQuery({
    queryKey: queryKeys.historySummary(Object.fromEntries(params)),
    queryFn: () =>
      apiFetch<ModelStatusHistorySummary>(
        `/api/models/catalog/history/summary${qs}`,
      ),
  });
}

export function useCreateCatalogEntry() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateModelCatalogRequest) =>
      apiFetch<ModelCatalog>("/api/models/catalog", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.modelCatalog });
      qc.invalidateQueries({ queryKey: queryKeys.models });
    },
  });
}

export function useUpdateCatalogEntry() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ catalogId, body }: { catalogId: string; body: UpdateModelCatalogRequest }) =>
      apiFetch<ModelCatalog>(`/api/models/catalog/${catalogId}`, {
        method: "PUT",
        body: JSON.stringify(body),
      }),
    onSuccess: (entry, variables) => {
      qc.invalidateQueries({ queryKey: ["model-summary", entry.model_name] });
      qc.invalidateQueries({ queryKey: queryKeys.modelCatalog });
      qc.invalidateQueries({ queryKey: queryKeys.models });
      qc.invalidateQueries({ queryKey: queryKeys.modelStatusHistory(variables.catalogId) });
    },
  });
}

export function useDeleteCatalogEntry() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (catalogId: string) =>
      apiFetch<{ deleted: boolean }>(`/api/models/catalog/${catalogId}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: queryKeys.modelCatalog });
      qc.invalidateQueries({ queryKey: queryKeys.models });
    },
  });
}

// ─── Budgets ────────────────────────────────────────────────────

export function useBudgets(page: number, pageSize: number, searchId: string, searchAmount: string, orphansOnly: boolean = false) {
  const params = new URLSearchParams();
  params.set("page", String(page));
  params.set("page_size", String(pageSize));
  if (searchId) params.set("search_id", searchId);
  if (searchAmount) params.set("search_amount", searchAmount);
  if (orphansOnly) params.set("orphans_only", "true");

  return useQuery({
    queryKey: ["budgets", { page, pageSize, searchId, searchAmount, orphansOnly }],
    queryFn: () => apiFetch<BudgetListResponse>(`/api/budgets?${params.toString()}`),
  });
}

export function useBudgetDetails(budgetId: string | null) {
  return useQuery({
    queryKey: ["budgets", budgetId, "details"],
    queryFn: () => apiFetch<BudgetDetails>(`/api/budgets/${budgetId}/details`),
    enabled: !!budgetId,
  });
}

export function useOrphanBudgets() {
  return useQuery({
    queryKey: ["budgets", "orphans"],
    queryFn: () => apiFetch<{ orphans: import("@/types").OrphanBudget[]; count: number }>("/api/budgets/orphans"),
  });
}

export function useDeleteOrphanBudgets() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => apiFetch<{ deleted: number }>("/api/budgets/orphans", { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["budgets"] });
    },
  });
}

export function useDeleteBudget() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (budgetId: string) =>
      apiFetch<{ deleted: boolean }>(`/api/budgets/${budgetId}`, { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["budgets"] });
    },
  });
}

export function useDeleteBudgetsBatch() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (budgetIds: string[]) =>
      apiFetch<{ deleted: number; skipped: number }>("/api/budgets/batch", {
        method: "DELETE",
        body: JSON.stringify(budgetIds),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["budgets"] });
    },
  });
}

// ─── Portal Settings ────────────────────────────────────────────

export interface PortalSettings {
  personal_keys_beta_enabled?: boolean;
  default_tpm_limit: number;
  default_rpm_limit: number;
  capacity_no_affinity_discount_percent?: number;
  default_team_id: string;
  hidden_teams: string[];
  /** Whether people may ask for a larger budget of their personal keys, and for how much at most. null is no limit. */
  personal_budget_requests_enabled: boolean;
  personal_budget_request_max: number | null;
  /** Whether new personal keys get no TPM and RPM in LiteLLM. It is changed where the default of people is. */
  personal_rates_only_gateway: boolean;
}

export function usePortalSettings() {
  return useQuery({
    queryKey: ["portal-settings"],
    queryFn: () => apiFetch<PortalSettings>("/api/settings"),
  });
}

export function useUpdatePortalSettings() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Partial<PortalSettings>) =>
      apiFetch<PortalSettings>("/api/settings", {
        method: "PUT",
        body: JSON.stringify(body),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["portal-settings"] });
    },
  });
}

// ─── Default Team Rules ──────────────────────────────────────────

export interface DefaultTeamRule {
  prefix: string;
  teams: string[];
}

export function useDefaultTeamRules() {
  return useQuery({
    queryKey: ["default-team-rules"],
    queryFn: () =>
      apiFetch<{ rules: DefaultTeamRule[] }>("/api/settings/default-team-rules").then(
        (r) => r.rules,
      ),
  });
}

export function useUpdateDefaultTeamRules() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (rules: DefaultTeamRule[]) =>
      apiFetch<{ rules: DefaultTeamRule[] }>("/api/settings/default-team-rules", {
        method: "PUT",
        body: JSON.stringify(rules),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["default-team-rules"] });
    },
  });
}

// ─── Hidden Teams ──────────────────────────────────────────────

export interface HiddenTeamsSettings {
  /** Hidden from discovery only — members keep seeing the team. */
  hidden_teams: string[];
  /** Hidden from members too — only super users see it. */
  hidden_teams_strict: string[];
}

export function useHiddenTeams(enabled = true) {
  return useQuery({
    queryKey: ["hidden-teams"],
    queryFn: () => apiFetch<HiddenTeamsSettings>("/api/settings/hidden-teams"),
    enabled,
  });
}

export type TeamVisibility = "visible" | "discovery" | "strict";

export function useUpdateTeamVisibility() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ teamId, mode }: { teamId: string; mode: TeamVisibility }) =>
      apiFetch<HiddenTeamsSettings>(`/api/settings/hidden-teams/${encodeURIComponent(teamId)}`, {
        method: "PATCH",
        body: JSON.stringify({ mode }),
      }),
    onSuccess: async (data) => {
      qc.setQueryData(["hidden-teams"], data);
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["hidden-teams"] }),
        qc.invalidateQueries({ queryKey: ["portal-settings"] }),
        qc.invalidateQueries({ queryKey: ["teams"] }),
        qc.invalidateQueries({ queryKey: ["keys"] }),
      ]);
    },
  });
}

// ─── Common pod labels / annotations ───────────────────────────

/** key → value: fixed text and/or {{model_name}} / {{namespace}} / {{gpu_type}} / {{metrics_port}}. */
export type PodLabelRules = Record<string, string>;
export type PodMetadataRules = { labels: PodLabelRules; annotations: PodLabelRules };

export function usePodLabels() {
  return useQuery({
    queryKey: ["pod-labels"],
    queryFn: () => apiFetch<PodMetadataRules>("/api/settings/pod-labels"),
  });
}

export function useUpdatePodLabels() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (rules: PodMetadataRules) =>
      apiFetch<PodMetadataRules>("/api/settings/pod-labels", {
        method: "PUT",
        body: JSON.stringify(rules),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["pod-labels"] });
    },
  });
}

export interface ModelSummaryBenchmark {
  tool: string;
  result: Record<string, unknown> | null;
  params: Record<string, unknown> | null;
  finished_at: string | null;
}

export interface ModelSummary {
  model_name: string;
  catalog: ModelCatalog | null;
  litellm_info: Record<string, unknown> | null;
  deployment_prices: Array<{
    id: string;
    input_cost_per_token: number | null;
    output_cost_per_token: number | null;
    cache_read_input_token_cost: number | null;
  }>;
  schedule_timezone: string;
  cost_schedule: Array<{
    days_of_week: number[];
    hour_start_local: number;
    hour_end_local: number;
    input_cost_per_token: number;
    output_cost_per_token: number;
    cache_read_cost_per_token: number | null;
    priority: number;
  }>;
  performance: ModelSummaryBenchmark | null;
  accuracy: ModelSummaryBenchmark | null;
  /** Which model answers by what the input is. null: always this one. */
  input_rule: Steps | null;
}

export function useModelSummary(modelName: string | null) {
  return useQuery({
    queryKey: ["model-summary", modelName],
    queryFn: () =>
      apiFetch<ModelSummary>(`/api/models/${encodeURIComponent(modelName!)}/summary`),
    enabled: !!modelName,
  });
}

export interface LiveLatencyMetric {
  status: string;
  p50_ms: number | null;
  lower_bound_ms?: number;
}

export interface LiveLatencyRow extends LatencyTarget {
  status: string;
  last_scraped_at: string | null;
  metrics: Record<LatencyMetric, LiveLatencyMetric>;
  recent?: LatencySample[];
  historyOnly?: boolean;
}

interface ModelLiveLatencyResult {
  rows: LiveLatencyRow[];
  unmapped_count: number;
  evaluated_at: string;
  window_seconds: number;
  refresh_seconds: number;
}

export interface LatencyHistoryRow extends LatencyTarget {
  scope_source?: "deployment_owner" | "deployment_target" | "observed_pods" | "current_pods" | "unavailable";
  history: Array<Omit<LatencySample, "at"> & { at: string }>;
  unavailable_metrics?: LatencyMetric[];
}

interface ModelLatencyHistoryResult {
  rows: LatencyHistoryRow[];
  end_at: string;
  history_seconds: number;
  step_seconds: number;
}

export function useModelLatencyHistory(modelName: string) {
  return useQuery({
    queryKey: ["model-live-latency-history", modelName],
    queryFn: ({ signal }) => apiFetch<ModelLatencyHistoryResult>(
      `/api/models/${encodeURIComponent(modelName)}/live-latency/history`, { signal, cache: "no-store" },
    ),
    // Backfill on entry or after returning to an idle tab. Live polls extend the graph.
    staleTime: 60_000,
    retry: 1,
  });
}

export function useModelLiveLatency(modelName: string) {
  const client = useQueryClient();
  const queryKey = ["model-live-latency", modelName];
  return useQuery({
    queryKey,
    queryFn: async ({ signal }) => {
      const latest = await apiFetch<ModelLiveLatencyResult>(
        `/api/models/${encodeURIComponent(modelName)}/live-latency`,
        { signal, cache: "no-store" },
      );
      const previous = client.getQueryData<ModelLiveLatencyResult>(queryKey);
      const oldRows = new Map(previous?.rows.map((row) => [latencyKey(row), row]));
      const evaluated = Date.parse(latest.evaluated_at);
      const at = Number.isFinite(evaluated) ? evaluated : Date.now();
      for (const row of latest.rows) {
        const key = latencyKey(row);
        const old = oldRows.get(key);
        oldRows.delete(key);
        if (row.status === "error" && !row.last_scraped_at) row.last_scraped_at = old?.last_scraped_at ?? null;
        const value = (name: LatencyMetric) => row.metrics[name].status === "ok" ? row.metrics[name].p50_ms : null;
        const bounds = Object.fromEntries(Object.entries(row.metrics)
          .filter(([, item]) => item.status === "above_range" && item.lower_bound_ms != null)
          .map(([metric, item]) => [metric, item.lower_bound_ms]));
        row.recent = appendLatencySample(old?.recent ?? [], {
          at,
          ttft: value("ttft"), e2e: value("e2e"), itl: value("itl"), lower_bounds_ms: bounds,
        }, latest.refresh_seconds * 1000);
      }
      for (const old of oldRows.values()) {
        const recent = retiredLatencySamples(old.recent ?? [], at);
        if (recent.length) latest.rows.push({ ...old, historyOnly: true, last_scraped_at: null, recent });
      }
      return latest;
    },
    staleTime: 0,
    refetchInterval: (query) => (query.state.data?.refresh_seconds ?? 15) * 1000,
    refetchIntervalInBackground: false,
    retry: false,
  });
}

// ─── Admin Users ────────────────────────────────────────────────

export function useAdminUsers(
  page: number,
  pageSize: number,
  search: string,
  role: string,
) {
  const params = new URLSearchParams();
  params.set("page", String(page));
  params.set("page_size", String(pageSize));
  if (search) params.set("search", search);
  if (role) params.set("role", role);

  return useQuery({
    queryKey: ["admin-users", { page, pageSize, search, role }],
    queryFn: () => apiFetch<AdminUserListResponse>(`/api/admin/users?${params.toString()}`),
  });
}

/** Global per-user usage over a date range (super user only). */
export function useAdminUsage(
  startDate: string,
  endDate: string,
  teamId: string,
  search: string,
  sortBy: "user_id" | "key_count" | "total_tokens" | "api_requests" | "spend",
  sortDir: "asc" | "desc",
  page: number,
  pageSize: number,
) {
  const params = new URLSearchParams();
  params.set("start_date", startDate);
  params.set("end_date", endDate);
  if (teamId) params.set("team_id", teamId);
  if (search) params.set("search", search);
  params.set("sort_by", sortBy);
  params.set("sort_dir", sortDir);
  params.set("page", String(page));
  params.set("page_size", String(pageSize));

  return useQuery({
    queryKey: ["admin-usage", { startDate, endDate, teamId, search, sortBy, sortDir, page, pageSize }],
    queryFn: () => apiFetch<AdminUsageResponse>(`/api/admin/usage?${params.toString()}`),
    enabled: !!startDate && !!endDate,
  });
}

/** One user's usage per key, then per model group (super user only).
 *  `userId` null is the bucket of usage that carries no user. */
export function useAdminUserUsageByKey(
  userId: string | null,
  startDate: string,
  endDate: string,
  teamId: string,
) {
  const params = new URLSearchParams();
  params.set("start_date", startDate);
  params.set("end_date", endDate);
  if (userId) params.set("user_id", userId);
  if (teamId) params.set("team_id", teamId);

  return useQuery({
    queryKey: ["admin-usage", "by-key", userId, { startDate, endDate, teamId }],
    queryFn: () => apiFetch<UsageByKeyResponse>(`/api/admin/usage/by-key?${params.toString()}`),
    enabled: !!startDate && !!endDate,
  });
}

/** Per-day usage totals for the admin usage calendar (super user only). */
export function useAdminUsageDaily(
  startDate: string,
  endDate: string,
  teamId: string,
) {
  const params = new URLSearchParams();
  params.set("start_date", startDate);
  params.set("end_date", endDate);
  if (teamId) params.set("team_id", teamId);

  return useQuery({
    queryKey: ["admin-usage", "daily", { startDate, endDate, teamId }],
    queryFn: () => apiFetch<AdminUsageDailyResponse>(`/api/admin/usage/daily?${params.toString()}`),
    enabled: !!startDate && !!endDate,
  });
}

export function useAdminUserDetail(userId: string) {
  return useQuery({
    queryKey: ["admin-users", userId, "detail"],
    queryFn: () => apiFetch<AdminUserDetail>(`/api/admin/users/${encodeURIComponent(userId)}`),
    enabled: !!userId,
  });
}

export function useUpdatePersonalAccess(userId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: PersonalAccessBody) =>
      apiFetch<{ user_id: string; models: string[]; personal_access: PersonalAccess; deleted_personal_keys: number }>(
        `/api/admin/users/${encodeURIComponent(userId)}/personal-access`,
        { method: "PATCH", body: JSON.stringify(body) },
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["admin-users"] });
      qc.invalidateQueries(LIMITS);
    },
  });
}

// ─── Model access groups (admin) ───────────────────────────────

const ACCESS_GROUPS_URL = "/api/admin/access-groups";
const accessGroupPath = (group: string) => `${ACCESS_GROUPS_URL}/${encodeURIComponent(group)}`;

export function useAccessGroups() {
  return useQuery({
    queryKey: ["access-groups"],
    queryFn: () => apiFetch<AccessGroupList>(ACCESS_GROUPS_URL),
  });
}

/** People on one page. */
export const PEOPLE_PAGE = 50;
const peoplePath = (path: string, search: string, page: number, more?: Record<string, string>) =>
  `${path}?${new URLSearchParams({ ...more, search, page: String(page), page_size: String(PEOPLE_PAGE) })}`;

export function useAccessGroupMembers(group: string, search: string, page: number) {
  return useQuery({
    queryKey: ["access-groups", group, "users", search, page],
    queryFn: () => apiFetch<PeoplePage<AccessGroupMember>>(peoplePath(`${accessGroupPath(group)}/users`, search, page)),
    placeholderData: keepPreviousData,
  });
}

/** Users whose personal-key grant reaches `model` (directly, via a group, or "all"). */
export function useModelPersonalUsers(model: string, search: string, page: number) {
  return useQuery({
    queryKey: ["access-groups", "model-users", model, search, page],
    queryFn: () => apiFetch<PeoplePage<ModelPersonalUser>>(peoplePath(`${ACCESS_GROUPS_URL}/model-users`, search, page, { model })),
    placeholderData: keepPreviousData,
  });
}

const DEFAULT_GROUP_URL = "/api/admin/default-access-group";

/** The group everybody gets. null: nobody gets one. */
export function useDefaultAccessGroup() {
  return useQuery({ queryKey: ["access-groups", "default"], queryFn: () => apiFetch<{ group: string | null }>(DEFAULT_GROUP_URL) });
}

/** Whom it would be given to now. */
export function useDefaultGroupPreview(group: string) {
  return useQuery({
    queryKey: ["access-groups", "default", "preview", group],
    queryFn: () => apiFetch<DefaultGroupPreview>(`${DEFAULT_GROUP_URL}/preview?${new URLSearchParams({ group })}`),
  });
}

/** Group changes touch model_info, so the model list (badges, scopes) refreshes too. */
function useAccessGroupMutation<TBody, TResult>(request: (body: TBody) => Promise<TResult>) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: request,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["access-groups"] });
      qc.invalidateQueries({ queryKey: queryKeys.models });
      qc.invalidateQueries({ queryKey: ["admin-users"] });
      qc.invalidateQueries(LIMITS);
    },
  });
}

export function useCreateAccessGroup() {
  return useAccessGroupMutation((body: { name: string; model_names: string[] }) =>
    apiFetch<{ name: string }>(ACCESS_GROUPS_URL, { method: "POST", body: JSON.stringify(body) }),
  );
}

export function useUpdateAccessGroup() {
  return useAccessGroupMutation(({ group, model_names }: { group: string; model_names: string[] }) =>
    apiFetch<{ name: string }>(accessGroupPath(group), { method: "PUT", body: JSON.stringify({ model_names }) }),
  );
}

export function useDeleteAccessGroup() {
  return useAccessGroupMutation((group: string) =>
    apiFetch<{ revoked_users: number }>(accessGroupPath(group), { method: "DELETE" }),
  );
}

/** Classify ids against a group without writing. */
const previewUsers = (group: string, user_ids: string[]) =>
  apiFetch<{ results: AccessGroupGrantResult[] }>(`${accessGroupPath(group)}/users`, {
    method: "POST",
    body: JSON.stringify({ user_ids, dry_run: true }),
  }).then((r) => r.results);

/** For the add dialog's pasted roster. */
export function usePreviewAccessGroupUsers() {
  return useMutation({
    mutationFn: ({ group, user_ids }: { group: string; user_ids: string[] }) => previewUsers(group, user_ids),
  });
}

/** What taking them out would do, without doing it. */
export function usePreviewRemoval() {
  return useMutation({
    mutationFn: ({ group, user_ids }: { group: string; user_ids: string[] }) => removeUsers(group, user_ids, true),
  });
}

/** Which of these people are in the group already. */
export function useMembersAmong(group: string, userIds: string[]) {
  return useQuery({
    queryKey: ["access-groups", group, "among", userIds],
    queryFn: () => previewUsers(group, userIds).then((rows) => rows.filter((r) => r.status === "already").map((r) => r.user_id)),
    enabled: userIds.length > 0,
  });
}

export function useSaveDefaultAccessGroup() {
  return useAccessGroupMutation((body: { group: string | null; give_now: boolean }) =>
    apiFetch<{ group: string | null; given: number }>(DEFAULT_GROUP_URL, { method: "PUT", body: JSON.stringify(body) }),
  );
}

export function useAddAccessGroupUsers() {
  return useAccessGroupMutation(({ group, user_ids }: { group: string; user_ids: string[] }) =>
    apiFetch<{ results: AccessGroupGrantResult[] }>(`${accessGroupPath(group)}/users`, {
      method: "POST",
      body: JSON.stringify({ user_ids }),
    }).then((r) => r.results),
  );
}

const removeUsers = (group: string, user_ids: string[], dry_run = false) =>
  apiFetch<{ results: AccessGroupRevokeResult[] }>(`${accessGroupPath(group)}/users/remove`, {
    method: "POST",
    body: JSON.stringify({ user_ids, dry_run }),
  }).then((r) => r.results);

export function useRemoveAccessGroupUsers() {
  return useAccessGroupMutation(({ group, user_ids }: { group: string; user_ids: string[] }) => removeUsers(group, user_ids));
}

/** Only the limits per model. TPM and RPM over all models are set with the key's budgets. */
export function useAdminUpdateKeyLimits() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      userId,
      token,
      modelTpmLimit,
      modelRpmLimit,
    }: {
      userId: string;
      token: string;
      modelTpmLimit: Record<string, number>;
      modelRpmLimit: Record<string, number>;
    }) =>
      apiFetch<{ status: string }>(
        `/api/admin/users/${encodeURIComponent(userId)}/keys/${encodeURIComponent(token)}/limits`,
        {
          method: "PATCH",
          body: JSON.stringify({
            model_tpm_limit: modelTpmLimit,
            model_rpm_limit: modelRpmLimit,
          }),
        },
      ),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({ queryKey: ["admin-users", variables.userId, "detail"] });
      qc.invalidateQueries({ queryKey: ["subject-limits"] });
    },
  });
}

export function useAdminRemoveUserFromTeam() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ userId, teamId }: { userId: string; teamId: string }) =>
      apiFetch<{ status: string }>(
        `/api/admin/users/${encodeURIComponent(userId)}/teams/${encodeURIComponent(teamId)}`,
        { method: "DELETE" },
      ),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({ queryKey: ["admin-users", variables.userId, "detail"] });
      qc.invalidateQueries({ queryKey: ["admin-users"] });
    },
  });
}

export function useAdminAssignUserToTeam() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      userId,
      teamId,
      role,
    }: {
      userId: string;
      teamId: string;
      role: "user" | "admin";
    }) =>
      apiFetch<{ status: string }>(
        `/api/admin/users/${encodeURIComponent(userId)}/teams`,
        {
          method: "POST",
          body: JSON.stringify({ team_id: teamId, role }),
        },
      ),
    onSuccess: (_data, variables) => {
      qc.invalidateQueries({ queryKey: ["admin-users", variables.userId, "detail"] });
      qc.invalidateQueries({ queryKey: ["admin-users"] });
    },
  });
}

// ─── Announcements ──────────────────────────────────────────────

export function useAnnouncements(includeUnpublished: boolean = false) {
  const qs = includeUnpublished ? "?include_unpublished=true" : "";
  return useQuery({
    queryKey: ["announcements", { includeUnpublished }],
    queryFn: () =>
      apiFetch<{ announcements: Announcement[] }>(`/api/announcements${qs}`).then(
        (r) => r.announcements,
      ),
  });
}

export function useCreateAnnouncement() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateAnnouncementRequest) =>
      apiFetch<Announcement>("/api/announcements", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["announcements"] }),
  });
}

export function useUpdateAnnouncement() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: UpdateAnnouncementRequest }) =>
      apiFetch<Announcement>(`/api/announcements/${id}`, {
        method: "PATCH",
        body: JSON.stringify(body),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["announcements"] }),
  });
}

export function useDeleteAnnouncement() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      apiFetch<{ status: string }>(`/api/announcements/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["announcements"] }),
  });
}

// ─── Model Deployments (serving) ─────────────────────────────

export function useModelDeployments() {
  return useQuery({
    queryKey: ["model-deployments"],
    queryFn: () =>
      apiFetch<{ deployments: ModelDeployment[] }>("/api/model-deployments").then(
        (r) => r.deployments,
      ),
  });
}

export function useModelDeployment(id: string) {
  return useQuery({
    queryKey: ["model-deployments", id],
    queryFn: () => apiFetch<ModelDeployment>(`/api/model-deployments/${id}`),
    enabled: !!id,
    refetchInterval: 15000,
  });
}

export function useDeploymentCapacity(id: string) {
  return useQuery({
    queryKey: ["model-deployments", id, "capacity"],
    queryFn: () => apiFetch<DeploymentCapacity>(`/api/model-deployments/${id}/capacity`),
    enabled: !!id,
    refetchInterval: 15000,
  });
}

export function useDeploymentCapacities() {
  return useQuery({
    queryKey: ["model-deployments", "capacity"],
    queryFn: () =>
      apiFetch<{ items: Record<string, DeploymentCapacity> }>("/api/model-deployments/capacity").then((r) => r.items),
  });
}

export function useDeploymentCapacityEstimate(id: string, enabled: boolean) {
  return useQuery({
    queryKey: ["model-deployments", id, "capacity-estimate"],
    queryFn: () => apiFetch<DeploymentCapacityEstimate>(`/api/model-deployments/${id}/capacity-estimate`),
    enabled: !!id && enabled,
  });
}

export function useDeploymentManifests(id: string) {
  return useQuery({
    queryKey: ["model-deployments", id, "manifests"],
    queryFn: ({ signal }) => apiFetch<{ manifests: ManifestPreview[]; missing: string[] }>(
      `/api/model-deployments/${id}/manifests`, { signal },
    ),
    retry: false,
  });
}

export function useScaleDeployment(id: string, role?: PdRole) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (replicas: number) =>
      apiFetch(`/api/model-deployments/${id}${role ? `/pools/${role}` : ""}/replicas`, {
        method: "PUT",
        body: JSON.stringify({ replicas }),
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["model-deployments"] }),
  });
}

export interface ExternalServingRegistration {
  id: string;
  model_name: string;
  api_base: string;
  litellm_model_id: string;
}

export interface ExternalServing {
  cluster_id: string | null;
  cluster_name: string;
  namespace: string;
  deployment_name: string;
  engine: "vllm" | "sglang";
  image: string;
  replicas: number;
  ready_replicas: number;
  status: string;
  status_message: string | null;
  created_at: string | null;
  model_path: string | null;
  labels: Record<string, string>;
  args: string[];
  registration: ExternalServingRegistration | null;
}

/** A LiteLLM registration whose serving was not found (or could not be checked). */
export interface ExternalRegistrationWithoutServing {
  registration: ExternalServingRegistration;
  cluster_id: string | null;
  cluster_name: string;
  namespace: string;
  deployment_name: string;
  state: "not_found" | "unknown";
}

export interface ExternalServingsResponse {
  servings: ExternalServing[];
  registrations_without_serving: ExternalRegistrationWithoutServing[];
  errors: { cluster: string; namespace?: string; message: string }[];
  scopes: ScopedItem[];
}

/** Reverse-parse a live non-portal Deployment into recipe form values (nothing is saved). */
export function useExternalRecipeDraft(
  target: { namespace: string; deployment_name: string; cluster_id?: string | null } | null,
) {
  const qs = new URLSearchParams();
  if (target) {
    qs.set("namespace", target.namespace);
    qs.set("deployment_name", target.deployment_name);
    if (target.cluster_id) qs.set("cluster_id", target.cluster_id);
  }
  return useQuery({
    queryKey: ["external-recipe-draft", target?.cluster_id ?? null, target?.namespace, target?.deployment_name],
    queryFn: () => apiFetch<RecipeDraftResponse>(`/api/model-deployments/external/recipe-draft?${qs.toString()}`),
    enabled: !!target,
    retry: false,
  });
}

export function useExternalServings(scope?: ServingScope | null) {
  const query = scope ? scopeQuery(scope, true) : "";
  return useQuery({
    queryKey: ["external-servings", query],
    queryFn: () => apiFetch<ExternalServingsResponse>(`/api/model-deployments/external${query}`),
    enabled: scope !== null,
  });
}

export interface RegisterExternalServingBody {
  cluster_id: string | null;
  namespace: string;
  deployment_name: string;
  model_name: string;
  served_model_name: string;
  api_base: string;
  append_v1?: boolean;
  api_key?: string;
  prices_per_million_tokens?: PricesPerMillion | null;
}

export function useRegisterExternalServing() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: RegisterExternalServingBody) =>
      apiFetch("/api/model-deployments/external/register", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => Promise.all(["external-servings", "serving-overview", "model-connections"].map(key =>
      queryClient.invalidateQueries({ queryKey: [key] })
    )),
  });
}

export function useUnregisterExternalServing() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (registrationId: string) =>
      apiFetch(`/api/model-deployments/external/register/${registrationId}`, { method: "DELETE" }),
    onSuccess: () => Promise.all(["external-servings", "serving-overview", "model-connections"].map(key =>
      queryClient.invalidateQueries({ queryKey: [key] })
    )),
  });
}

/** Status event history for one deployment. Polls so the timeline stays live. */
export function useModelDeploymentEvents(id: string) {
  return useQuery({
    queryKey: ["model-deployments", id, "events"],
    queryFn: () =>
      apiFetch<{ events: ModelDeploymentEvent[] }>(`/api/model-deployments/${id}/events`).then(
        (r) => r.events,
      ),
    enabled: !!id,
    refetchInterval: 15000,
  });
}

export function useDeleteModelDeployment() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      apiFetch<{ deleted: boolean; id: string }>(`/api/model-deployments/${id}`, { method: "DELETE" }),
    onSuccess: () => Promise.all(["model-deployments", "model-connections"].map(key =>
      qc.invalidateQueries({ queryKey: [key] })
    )),
  });
}

/**
 * Rename a deployment in LiteLLM (null = back to model_name). The reconciler registers the new name
 * when Ready, only for a deployment that was registered or whose registration request stands.
 */
export function useUpdateDeploymentLitellmName(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (litellm_model_name: string | null) =>
      apiFetch<ModelDeployment & { warnings?: string[] }>(`/api/model-deployments/${id}`, {
        method: "PUT",
        body: JSON.stringify({ litellm_model_name }),
      }),
    onSuccess: () => Promise.all(["model-deployments", "model-connections"].map(key =>
      qc.invalidateQueries({ queryKey: [key] })
    )),
  });
}

export function useRetryAggregatedRouter(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => apiFetch<ModelDeployment>(`/api/model-deployments/${id}/router/retry`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["model-deployments", id] }),
  });
}

/** What registering a deployment would do right now, for the call name asked about. */
export interface DeploymentRegistrationStatus {
  state: RegistrationState;
  suggested_name: string;
  model_name: string;
  litellm_model: string | null;
  api_base: string | null;
  ready: boolean;
  reason: string | null;
  same_name_connections: number | null;
  /** What an earlier entry had. A registration gives it to the new one. */
  saved_prices_per_million_tokens: SavedPrices | null;
  saved_access_groups: string[];
}

export function useDeploymentRegistration(id: string | null, name: string) {
  const qs = name ? `?name=${encodeURIComponent(name)}` : "";
  return useQuery({
    queryKey: ["model-deployments", id, "litellm-registration", name],
    queryFn: () => apiFetch<DeploymentRegistrationStatus>(`/api/model-deployments/${id}/litellm-registration${qs}`),
    enabled: !!id,
    // Another name for the same deployment: what was shown stays until the answer for that name is there.
    placeholderData: (shown, query) => (query?.queryKey[1] === id ? shown : undefined),
  });
}

const REGISTRATION_KEYS = ["model-deployments", "model-connections", "serving-overview"];

function invalidateRegistrations(qc: ReturnType<typeof useQueryClient>) {
  return Promise.all([
    ...REGISTRATION_KEYS.map(key => qc.invalidateQueries({ queryKey: [key] })),
    qc.invalidateQueries({ queryKey: queryKeys.models }),
  ]);
}

/**
 * Ask for the deployment to be registered in LiteLLM. What is undefined stays as it is; a null name goes
 * back to the deployment's own name, and null prices register it without prices.
 */
export function useRegisterDeployment(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ name, prices }: { name?: string | null; prices?: PricesPerMillion | null }) =>
      apiFetch<ModelDeployment & { registration_reason: string | null }>(
        `/api/model-deployments/${id}/litellm-registration`,
        { method: "POST", body: JSON.stringify({ litellm_model_name: name, prices_per_million_tokens: prices }) },
      ),
    onSuccess: () => invalidateRegistrations(qc),
  });
}

export function useUnregisterDeployment(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => apiFetch<ModelDeployment>(`/api/model-deployments/${id}/litellm-registration`, { method: "DELETE" }),
    onSuccess: () => invalidateRegistrations(qc),
  });
}

/**
 * Admin edit of a deployment's llm-d release and image tags. Send only what changed; on a deployment
 * without a release, a release in the body makes a refused conversion a 400 (otherwise the save
 * succeeds and the reason comes back in `warnings`).
 */
export function useUpdateDeploymentRelease(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ConvertRouterBody) =>
      apiFetch<ModelDeployment>(`/api/model-deployments/${id}`, { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: () => Promise.all(["model-deployments", "model-connections", "llmd-stacks"].map(key =>
      qc.invalidateQueries({ queryKey: [key] })
    )),
  });
}

/** What re-applying `recipeId` (null = the deployment's own recipe) would change, and what the rollout needs. */
export function useRecipeDiff(id: string, recipeId: string | null, enabled: boolean) {
  const qs = recipeId ? `?recipe_id=${encodeURIComponent(recipeId)}` : "";
  return useQuery({
    queryKey: ["model-deployments", id, "recipe-diff", recipeId],
    queryFn: () => apiFetch<RecipeDiff>(`/api/model-deployments/${id}/recipe-diff${qs}`),
    enabled: enabled && !!id,
    retry: false,
  });
}

/** Overlay the recipe's serving fields on the deployment and roll it (names, replicas, ingress stay). */
export function useReapplyDeployment(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (recipe_id: string | null) =>
      apiFetch<ModelDeployment>(`/api/model-deployments/${id}/reapply`, {
        method: "POST",
        body: JSON.stringify({ recipe_id }),
      }),
    onSuccess: () => Promise.all(["model-deployments", "model-connections"].map(key =>
      qc.invalidateQueries({ queryKey: [key] })
    )),
  });
}

function useLiveChangesAction(id: string, action: "import" | "discard") {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (live_hash: string) =>
      apiFetch<ModelDeployment>(`/api/model-deployments/${id}/live-changes/${action}`, {
        method: "POST",
        body: JSON.stringify({ live_hash }),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["model-deployments"] }),
  });
}

/** Take the engine values changed in the cluster into this deployment's settings (no rollout). */
export const useImportLiveChanges = (id: string) => useLiveChangesAction(id, "import");

/** Replace the engine values changed in the cluster with the portal's (rolls the pods). */
export const useDiscardLiveChanges = (id: string) => useLiveChangesAction(id, "discard");

// ─── Benchmark Runs ─────────────────────────────────────────

export function useBenchmarks(filters: {
  experiment?: string;
  model_name?: string;
  tool?: string;
  status?: string;
  limit?: number;
  offset?: number;
}, enabled = true) {
  const params = new URLSearchParams();
  if (filters.model_name) params.set("model_name", filters.model_name);
  if (filters.tool) params.set("tool", filters.tool);
  if (filters.experiment) params.set("experiment", filters.experiment);
  if (filters.status) params.set("status_filter", filters.status);
  if (filters.limit) params.set("limit", String(filters.limit));
  if (filters.offset) params.set("offset", String(filters.offset));
  const qs = params.toString() ? `?${params.toString()}` : "";

  return useQuery({
    queryKey: ["benchmarks", filters],
    enabled,
    queryFn: () =>
      apiFetch<BenchmarkListResponse>(`/api/benchmarks${qs}`).then((r) => r.runs),
    // Refresh while jobs are still pending/running.
    refetchInterval: 5000,
  });
}

export function useBenchmarkModelGroups(filters: { experiment?: string; status?: string }) {
  const params = new URLSearchParams();
  if (filters.experiment) params.set("experiment", filters.experiment);
  if (filters.status) params.set("status_filter", filters.status);
  return useQuery({
    queryKey: ["benchmarks", "model-groups", filters],
    queryFn: () => apiFetch<{ models: BenchmarkModelGroup[] }>(`/api/benchmarks/model-groups?${params}`).then(r => r.models),
    refetchInterval: 5000,
  });
}

export function useBenchmark(id: string) {
  return useQuery({
    queryKey: ["benchmarks", id],
    queryFn: () => apiFetch<BenchmarkRun>(`/api/benchmarks/${id}`),
    enabled: !!id,
    refetchInterval: (query) => {
      const data = query.state.data as BenchmarkRun | undefined;
      if (!data) return 5000;
      return data.status === "pending" || data.status === "running" ? 5000 : false;
    },
  });
}

export function useCancelBenchmark() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      apiFetch<BenchmarkRun>(`/api/benchmarks/${id}/cancel`, { method: "POST" }),
    onSuccess: (_data, id) => {
      qc.invalidateQueries({ queryKey: ["benchmarks"] });
      qc.invalidateQueries({ queryKey: ["benchmarks", id] });
    },
  });
}

export function useDeleteBenchmark() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      apiFetch<{ ok: boolean }>(`/api/benchmarks/${id}`, { method: "DELETE" }),
    onSuccess: (_data, id) => {
      qc.invalidateQueries({ queryKey: ["benchmarks"] });
      qc.removeQueries({ queryKey: ["benchmarks", id] });
    },
  });
}

export function useBenchmarkBulk(ids: string[]) {
  // Fetch N runs in parallel. Reuses the per-run query cache so opening a
  // comparison after viewing a detail page hits cache without re-fetching.
  const results = useQueries({
    queries: ids.map((id) => ({
      queryKey: ["benchmarks", id],
      queryFn: () => apiFetch<BenchmarkRun>(`/api/benchmarks/${id}`),
      enabled: !!id,
    })),
  });
  return {
    runs: results.map((r) => r.data).filter((r): r is BenchmarkRun => !!r),
    isLoading: results.some((r) => r.isLoading),
    isError: results.some((r) => r.isError),
  };
}

export function useCreateBenchmark() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateBenchmarkRequest) =>
      apiFetch<BenchmarkRun>("/api/benchmarks", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["benchmarks"] }),
  });
}

const presetQuery = {
  queryKey: ["benchmark-presets"],
  queryFn: () => apiFetch<import("@/types").BenchmarkPresetSettings>("/api/benchmarks/presets"),
  staleTime: Infinity,
};
export function useBenchmarkPresets() {
  return useQuery({ ...presetQuery, select: r => r.presets });
}
export function useBenchmarkPresetSettings() {
  return useQuery(presetQuery);
}
export function useSaveBenchmarkPresets() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: import("@/types").BenchmarkPresetSettings) => apiFetch<import("@/types").BenchmarkPresetSettings>("/api/benchmarks/presets", { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: data => qc.setQueryData(presetQuery.queryKey, data),
  });
}

// ─── K8s Clusters (admin) ──────────────────────────────────────────

export interface PrometheusSettingsBody {
  prometheus_url?: string | null;
  prometheus_shared?: boolean;
  prometheus_cluster_label?: string | null;
  prometheus_cluster_value?: string | null;
  prometheus_namespace_label?: string | null;
  prometheus_pod_label?: string | null;
  prometheus_bearer_token?: string | null;
}

/** Which labels the metrics of the engines really carry, and whether the names of the settings fit. */
export interface PrometheusTestResult {
  ok: boolean;
  state: "found" | "better_labels" | "other_labels" | "no_pod_label" | "renamed" | "none" | "unreachable";
  /** The pods that the names of the settings tell. */
  pods: number;
  labels: { name: string; example: string; use: "namespace" | "pod" | "cluster" | null }[];
  suggestion: { namespace: string; pod: string; pods: number } | null;
}

export interface CreateK8sClusterBody extends PrometheusSettingsBody {
  name: string;
  context: string;
  namespace?: string;
  argocd_namespace?: string;
  argocd_host_cluster_id?: string | null;
  argocd_dest_server?: string | null;
  kubeconfig: string;
  oidc_ca_pem?: string;
  description?: string | null;
  is_default?: boolean;
  bench_storage_id?: string | null;
  bench_mount_path?: string | null;
  gpu_label_key?: string;
}

export type UpdateK8sClusterBody = Partial<CreateK8sClusterBody>;

type K8sClustersResponse = { clusters: K8sClusterSummary[]; default_namespace: string };

const k8sClustersQuery = {
  queryKey: ["k8s-clusters"],
  queryFn: () => apiFetch<K8sClustersResponse>("/api/admin/k8s-clusters"),
};

export function useK8sClusters() {
  return useQuery({ ...k8sClustersQuery, select: (r: K8sClustersResponse) => r.clusters });
}

export function useK8sClusterSettings() {
  return useQuery(k8sClustersQuery);
}

/** The namespace a deploy to `clusterId` uses when none is typed: the cluster's, else the portal default (`""` = portal default cluster). */
export function useDefaultNamespace(clusterId: string): string {
  const { data } = useK8sClusterSettings();
  const cluster = data?.clusters.find((c) => c.id === clusterId);
  return cluster?.namespace || data?.default_namespace || "default";
}

export function useCreateK8sCluster() {
  const qc = useQueryClient();
  return useMutation({
    gcTime: 0,
    mutationFn: (body: CreateK8sClusterBody) =>
      apiFetch<K8sClusterSummary>("/api/admin/k8s-clusters", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["k8s-clusters"] }),
  });
}

export function useUpdateK8sCluster() {
  const qc = useQueryClient();
  return useMutation({
    gcTime: 0,
    mutationFn: ({ id, body }: { id: string; body: UpdateK8sClusterBody }) =>
      apiFetch<K8sClusterSummary>(`/api/admin/k8s-clusters/${id}`, {
        method: "PUT",
        body: JSON.stringify(body),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["k8s-clusters"] }),
  });
}

export function useDeleteK8sCluster() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      apiFetch<{ ok: boolean }>(`/api/admin/k8s-clusters/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["k8s-clusters"] }),
  });
}

/** Test an unsaved kubeconfig+context (before the cluster is created). */
export function useTestK8sCluster() {
  return useMutation({
    mutationFn: (body: { kubeconfig: string; context: string; oidc_ca_pem?: string }) =>
      apiFetch<ClusterTestResult>("/api/admin/k8s-clusters/test", {
        method: "POST",
        body: JSON.stringify(body),
      }),
  });
}

export function useTestClusterPrometheus() {
  return useMutation({
    gcTime: 0,
    mutationFn: (body: PrometheusSettingsBody & { cluster_id?: string }) =>
      apiFetch<PrometheusTestResult>(
        "/api/admin/k8s-clusters/prometheus/test",
        { method: "POST", body: JSON.stringify(body) },
      ),
  });
}

/** Test a stored cluster's connection by id. */
export function useTestSavedK8sCluster() {
  return useMutation({
    mutationFn: (id: string) =>
      apiFetch<ClusterTestResult>(`/api/admin/k8s-clusters/${id}/test`, { method: "POST" }),
  });
}

// ─── llm-d stacks ────────────────────────────────────────────

export interface CreateLlmdStackBody {
  name: string;
  target_model_name: string;
  cluster_id: string | null;
  namespace?: string;
  values_yaml?: string;
  chart_repo?: string | null;
  chart_name?: string | null;
  chart_version?: string | null;
  epp_registry?: string | null;
  epp_repository?: string | null;
  epp_tag?: string | null;
  ingress_host?: string | null;
  ingress_class?: string | null;
  direct_route_enabled?: boolean;
  direct_ingress_host?: string | null;
  /** When set, the chart and EPP image come from this release; leave the free fields out. */
  llmd_release_id?: string | null;
}

export interface UpdateLlmdStackBody {
  namespace?: string;
  values_yaml?: string;
  chart_repo?: string | null;
  chart_name?: string | null;
  chart_version?: string | null;
  epp_registry?: string | null;
  epp_repository?: string | null;
  epp_tag?: string | null;
  ingress_host?: string | null;
  ingress_class?: string | null;
  direct_route_enabled?: boolean;
  direct_ingress_host?: string | null;
  /** When set, the chart and EPP image come from this release; leave the free fields out. */
  llmd_release_id?: string | null;
}

export interface LlmdChartDefaults {
  chart_repo: string;
  chart_name: string;
  chart_version: string;
  epp_registry: string;
  epp_repository: string;
  epp_tag: string;
  ingress_class: string;
  ingress_domain: string;
}

export function useLlmdChartDefaults() {
  return useQuery({
    queryKey: ["llmd-stacks", "chart-defaults"],
    queryFn: () => apiFetch<LlmdChartDefaults>("/api/admin/llmd-stacks/chart-defaults"),
  });
}

export function useLlmdStacks() {
  return useQuery({
    queryKey: ["llmd-stacks"],
    queryFn: () =>
      apiFetch<{ stacks: LlmdStackSummary[] }>("/api/admin/llmd-stacks").then((r) => r.stacks),
  });
}

/** How a stack's values were applied: rendered snapshot + live ArgoCD state. */
export function useLlmdStackApplied(id: string) {
  return useQuery({
    queryKey: ["llmd-stacks", id, "applied"],
    queryFn: () => apiFetch<LlmdAppliedResponse>(`/api/admin/llmd-stacks/${id}/applied`),
    enabled: !!id,
  });
}

export function useCreateLlmdStack() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateLlmdStackBody) =>
      apiFetch<LlmdStackSummary>("/api/admin/llmd-stacks", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["llmd-stacks"] }),
  });
}

export function useUpdateLlmdStack() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: UpdateLlmdStackBody }) =>
      apiFetch<LlmdStackSummary>(`/api/admin/llmd-stacks/${id}`, {
        method: "PUT",
        body: JSON.stringify(body),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["llmd-stacks"] }),
  });
}

export function useDeleteLlmdStack() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      apiFetch<{ ok: boolean }>(`/api/admin/llmd-stacks/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["llmd-stacks"] }),
  });
}

interface LlmdDefaultValuesResponse {
  values: Record<string, unknown>;
  values_yaml: string;
}

export interface LlmdDefaultValuesBody {
  target_model_name: string;
  endpoint_selector?: string;
}

/** Fetch the starter values.yaml for a target model (for the new-stack editor). */
export function useLlmdDefaultValues() {
  return useMutation({
    mutationFn: (body: LlmdDefaultValuesBody) =>
      apiFetch<LlmdDefaultValuesResponse>("/api/admin/llmd-stacks/default-values", {
        method: "POST",
        body: JSON.stringify(body),
      }),
  });
}

// ─── Serving Recipes ──────────────────────────────────────────

export function useServingRecipes() {
  return useQuery({
    queryKey: ["serving-recipes"],
    queryFn: () =>
      apiFetch<{ recipes: ServingRecipe[] }>("/api/admin/serving-recipes").then((r) => r.recipes),
  });
}

export function useServingRecipe(id: string) {
  return useQuery({
    queryKey: ["serving-recipe", id],
    queryFn: () => apiFetch<ServingRecipe>(`/api/admin/serving-recipes/${id}`),
  });
}

/** Where the recipe is sized when the address names no target: a cluster that has its GPU profiles and storages. */
export function useRecipeDefaultTarget(recipe: ServingRecipe, enabled: boolean) {
  return useQuery({
    queryKey: ["recipe-default-target", recipe.id, recipe.updated_at],
    queryFn: () => apiFetch<RecipeDefaultTarget>(`/api/admin/serving-recipes/${recipe.id}/default-target`),
    enabled,
    retry: false,
  });
}

export function useSavedRecipeCapacity(recipe: ServingRecipe, body: {
  cluster_id: string | null; namespace: string | null; capacity_scenario: CapacityScenario;
}, enabled: boolean) {
  const qc = useQueryClient();
  const queryKey = ["saved-recipe-capacity", recipe.id, recipe.updated_at, body];
  const load = (refresh_metadata: boolean) =>
    apiFetch<SavedRecipeCapacity>(`/api/admin/serving-recipes/${recipe.id}/kv-capacity`, {
      method: "POST",
      body: JSON.stringify(refresh_metadata ? { ...body, refresh_metadata } : body),
    });
  const query = useQuery({
    queryKey,
    queryFn: () => load(false),
    enabled,
    retry: false,
    refetchInterval: query => query.state.data?.pools.some(pool => pool.pending) ? 4000 : false,
  });
  // The portal keeps what it read about the model. This reads it again, once; the polls
  // that follow wait for that read instead of asking for another.
  const recalculate = () => qc.fetchQuery({ queryKey, queryFn: () => load(true), staleTime: 0, retry: false });
  return { ...query, recalculate };
}

/** What validations measured with the recipe's current settings. Saving other settings asks again. */
export function useRecipeMeasuredThroughput(recipe: ServingRecipe) {
  return useQuery({
    queryKey: ["recipe-measured-throughput", recipe.id, recipe.updated_at],
    queryFn: () => apiFetch<RecipeMeasuredThroughput>(`/api/admin/serving-recipes/${recipe.id}/measured-throughput`),
    retry: false,
  });
}

export function useSavedRecipeThroughput(recipe: ServingRecipe, clusterId: string | null, namespace: string | null,
  scenario: ThroughputScenario | null) {
  return useQuery({
    queryKey: ["saved-recipe-throughput", recipe.id, recipe.updated_at, clusterId, namespace, scenario],
    queryFn: ({ signal }) => apiFetch<SavedRecipeThroughput>(`/api/admin/serving-recipes/${recipe.id}/throughput`, {
      method: "POST",
      body: JSON.stringify({ cluster_id: clusterId, namespace, ...scenario }),
      signal,
    }),
    enabled: scenario !== null,
    retry: false,
    refetchInterval: query => query.state.data?.pending ? 4000 : false,
  });
}

export function useCreateServingRecipe() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ServingRecipeCreateBody) =>
      apiFetch<ServingRecipe>("/api/admin/serving-recipes", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: saved => {
      qc.setQueryData(["serving-recipe", saved.id], saved);
      qc.invalidateQueries({ queryKey: ["serving-recipes"] });
      qc.invalidateQueries({ queryKey: ["model-deployments"] });
    },
  });
}

/** Render the manifests a deploy of an unsaved recipe would apply (no writes); off while `body` is null. */
export function usePreviewServingRecipe(body: ServingRecipePreviewBody | null) {
  const qc = useQueryClient();
  const queryKey = ["serving-recipe-preview", body];
  const load = (refresh_metadata: boolean) =>
    apiFetch<ServingRecipePreview>("/api/admin/serving-recipes/preview", {
      method: "POST",
      body: JSON.stringify(refresh_metadata ? { ...body, refresh_metadata } : body),
    });
  const query = useQuery({
    queryKey,
    queryFn: () => load(false),
    enabled: body !== null,
    refetchInterval: q => q.state.data?.kv_capacity?.pools.some(p => p.pending) ? 4000 : false,
    retry: false,
    placeholderData: keepPreviousData, // live preview: keep the last YAML while the next one renders
  });
  // Render again and, when capacity is shown, read the model metadata again instead of the stored result.
  const rerender = () => qc.fetchQuery({ queryKey, queryFn: () => load(true), staleTime: 0, retry: false });
  return { ...query, rerender };
}

const LLMD_RELEASES_KEY = ["llmd-releases"];

/** Registered llm-d releases (chart + image versions), newest first. */
export function useLlmdReleases() {
  return useQuery({
    queryKey: LLMD_RELEASES_KEY,
    queryFn: () => apiFetch<LlmdRelease[]>("/api/admin/llmd/releases"),
  });
}

export function useCreateLlmdRelease() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: LlmdReleaseInput) =>
      apiFetch<LlmdRelease>("/api/admin/llmd/releases", { method: "POST", body: JSON.stringify(body) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: LLMD_RELEASES_KEY }),
  });
}

export function useUpdateLlmdRelease() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: LlmdReleaseInput }) =>
      apiFetch<LlmdRelease>(`/api/admin/llmd/releases/${id}`, { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: () => qc.invalidateQueries({ queryKey: LLMD_RELEASES_KEY }),
  });
}

export function useSetDefaultLlmdRelease() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => apiFetch<LlmdRelease>(`/api/admin/llmd/releases/${id}/default`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: LLMD_RELEASES_KEY }),
  });
}

export function useArchiveLlmdRelease() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, archived }: { id: string; archived: boolean }) =>
      apiFetch<LlmdRelease>(`/api/admin/llmd/releases/${id}/archive`, {
        method: "POST",
        body: JSON.stringify({ archived }),
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: LLMD_RELEASES_KEY }),
  });
}

/** The code-defined router feature sets (router-v0.9, router-v1); they change only with a portal release. */
export function useLlmdFeatureSets() {
  return useQuery({
    queryKey: ["llmd-feature-sets"],
    queryFn: () => apiFetch<LlmdFeatureSet[]>("/api/admin/llmd/feature-sets"),
    staleTime: Infinity,
  });
}

/** The values.yaml and EPP config a router renders to for a release (a mutation: started by a button or an edit, not by opening a screen). */
export function useRouterRender() {
  return useMutation({
    mutationFn: (body: RouterRenderBody) =>
      apiFetch<RouterRenderResult>("/api/admin/serving-recipes/router-render", {
        method: "POST",
        body: JSON.stringify(body),
      }),
  });
}

/** Give a running deployment without a router its llm-d router (the Ingress moves once the router is healthy). */
export function useConvertDeploymentRouter(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ConvertRouterBody) =>
      apiFetch<ModelDeployment>(`/api/model-deployments/${id}/router/convert`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => Promise.all(["model-deployments", "llmd-stacks"].map(key =>
      qc.invalidateQueries({ queryKey: [key] })
    )),
  });
}

export function useUpdateServingRecipe() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: ServingRecipeInput }) =>
      apiFetch<ServingRecipe>(`/api/admin/serving-recipes/${id}`, {
        method: "PUT",
        body: JSON.stringify(body),
      }),
    onSuccess: saved => {
      qc.setQueryData(["serving-recipe", saved.id], saved);
      qc.invalidateQueries({ queryKey: ["saved-recipe-capacity", saved.id] });
      qc.invalidateQueries({ queryKey: ["saved-recipe-throughput", saved.id] });
      qc.invalidateQueries({ queryKey: ["serving-recipes"] });
    },
  });
}

export function useDeleteServingRecipe() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      apiFetch<{ deleted: boolean }>(`/api/admin/serving-recipes/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["serving-recipes"] }),
  });
}

// Create a model deployment via the existing backend endpoint (no create UI
// existed before; the Deploy-from-recipe dialog is the first caller).
export function useCreateDeployment() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateDeploymentBody) =>
      apiFetch<ModelDeployment>("/api/model-deployments", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    onSuccess: () => Promise.all(["model-deployments", "serving-overview", "team-deployments"].map(key =>
      qc.invalidateQueries({ queryKey: [key] })
    )),
  });
}

// ─── GPU type profiles ───────────────────────────────────────────────────────

/** `null` cluster = the portal default cluster ("default" in the URL). */
const gpuClusterPath = (clusterId: string | null) => `/api/admin/k8s-clusters/${clusterId ?? "default"}`;

export function useGpuProfiles(clusterId: string | null, enabled = true) {
  return useQuery({
    queryKey: ["gpu-profiles", clusterId ?? "default"],
    queryFn: () => apiFetch<GpuProfilesResponse>(`${gpuClusterPath(clusterId)}/gpu-profiles`),
    enabled,
  });
}

export function useCreateGpuProfile(clusterId: string | null) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: GpuProfileInput) =>
      apiFetch<GpuProfile>(`${gpuClusterPath(clusterId)}/gpu-profiles`, { method: "POST", body: JSON.stringify(body) }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["gpu-profiles"] });
      qc.invalidateQueries({ queryKey: ["gpu-types"] });
      qc.invalidateQueries({ queryKey: ["gpu-nodes"] });
    },
  });
}

export function useUpdateGpuProfile(clusterId: string | null) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: GpuProfileInput }) =>
      apiFetch<GpuProfile>(`${gpuClusterPath(clusterId)}/gpu-profiles/${id}`, { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["gpu-profiles"] });
      qc.invalidateQueries({ queryKey: ["gpu-types"] });
      qc.invalidateQueries({ queryKey: ["gpu-nodes"] });
    },
  });
}

export function useDeleteGpuProfile(clusterId: string | null) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      apiFetch<{ deleted: boolean }>(`${gpuClusterPath(clusterId)}/gpu-profiles/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["gpu-profiles"] });
      qc.invalidateQueries({ queryKey: ["gpu-types"] });
      qc.invalidateQueries({ queryKey: ["gpu-nodes"] });
    },
  });
}

// ─── Storage ───────────────────────────────────────────────────────────────

export function useStorages(params: { kind?: string; q?: string } = {}) {
  const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v) as [string, string][]).toString();
  return useQuery({
    queryKey: ["storages", params],
    queryFn: () => apiFetch<{ storages: Storage[] }>(`/api/admin/storages${qs ? `?${qs}` : ""}`).then((r) => r.storages),
  });
}

export function useStorage(id: string) {
  return useQuery({ queryKey: ["storage", id], queryFn: () => apiFetch<StorageDetail>(`/api/admin/storages/${id}`) });
}

function useStorageInvalidate() {
  const qc = useQueryClient();
  return (id?: string) => {
    qc.invalidateQueries({ queryKey: ["storages"] });
    if (id) {
      qc.invalidateQueries({ queryKey: ["storage", id] });
      qc.invalidateQueries({ queryKey: ["storage-status", id] });
    }
  };
}

export function useCreateStorage() {
  const invalidate = useStorageInvalidate();
  return useMutation({
    mutationFn: (body: StorageInput) => apiFetch<Storage>("/api/admin/storages", { method: "POST", body: JSON.stringify(body) }),
    onSuccess: () => invalidate(),
  });
}

export function useUpdateStorage(id: string) {
  const invalidate = useStorageInvalidate();
  return useMutation({
    mutationFn: (body: StorageInput) => apiFetch<Storage>(`/api/admin/storages/${id}`, { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: () => invalidate(id),
  });
}

export function useDeleteStorage() {
  const invalidate = useStorageInvalidate();
  return useMutation({
    mutationFn: (id: string) => apiFetch<{ deleted: boolean }>(`/api/admin/storages/${id}`, { method: "DELETE" }),
    onSuccess: () => invalidate(),
  });
}

export function useCreateStorageBinding(storageId: string) {
  const invalidate = useStorageInvalidate();
  return useMutation({
    mutationFn: (body: StorageBindingInput) =>
      apiFetch<StorageBinding>(`/api/admin/storages/${storageId}/bindings`, { method: "POST", body: JSON.stringify(body) }),
    onSuccess: () => invalidate(storageId),
  });
}

export function useUpdateStorageBinding(storageId: string) {
  const invalidate = useStorageInvalidate();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: StorageBindingInput }) =>
      apiFetch<StorageBinding>(`/api/admin/storages/${storageId}/bindings/${id}`, { method: "PUT", body: JSON.stringify(body) }),
    onSuccess: () => invalidate(storageId),
  });
}

export function useDeleteStorageBinding(storageId: string) {
  const invalidate = useStorageInvalidate();
  return useMutation({
    mutationFn: ({ id, dryRun }: { id: string; dryRun: boolean }) =>
      apiFetch<{ deleted: boolean; affected_deployments: { id: string; model_name: string }[] }>(
        `/api/admin/storages/${storageId}/bindings/${id}?dry_run=${dryRun}`, { method: "DELETE" },
      ),
    onSuccess: (r) => { if (r.deleted) invalidate(storageId); },
  });
}

export function useStorageBindingStatus(storageId: string) {
  return useQuery({
    queryKey: ["storage-status", storageId],
    queryFn: () =>
      apiFetch<{ status: Record<string, PvcPhase | null> }>(`/api/admin/storages/${storageId}/bindings/status`).then((r) => r.status),
    staleTime: 30_000,
  });
}

export function useClusterPvcs(clusterId: string | null, namespace: string, enabled: boolean) {
  return useQuery({
    queryKey: ["cluster-pvcs", clusterId ?? "default", namespace],
    queryFn: () =>
      apiFetch<{ pvcs: ClusterPvc[]; error: string | null }>(
        `${gpuClusterPath(clusterId)}/pvcs?namespace=${encodeURIComponent(namespace)}`,
      ),
    enabled: enabled && !!namespace,
  });
}

export function useResolveStorages(storageIds: string[], clusterId: string | null, namespace: string) {
  return useQuery({
    queryKey: ["storage-resolve", storageIds, clusterId ?? "default", namespace],
    queryFn: () =>
      apiFetch<{ results: StorageResolution[] }>("/api/admin/storages/resolve", {
        method: "POST",
        body: JSON.stringify({ storage_ids: storageIds, cluster_id: clusterId, namespace }),
      }).then((r) => r.results),
    enabled: storageIds.length > 0 && !!namespace,
  });
}

/** Live node scan (read-only, best effort); off until `enabled` so dialogs don't hit the cluster on mount. */
export function useGpuNodes(clusterId: string | null, enabled = true) {
  return useQuery({
    queryKey: ["gpu-nodes", clusterId ?? "default"],
    queryFn: () => apiFetch<GpuNodesResponse>(`${gpuClusterPath(clusterId)}/gpu-nodes`),
    enabled,
    staleTime: 30_000,
    retry: false,
  });
}

export function useGpuTypes() {
  return useQuery({
    queryKey: ["gpu-types"],
    queryFn: () => apiFetch<{ types: GpuTypeOption[] }>("/api/admin/gpu-types").then((r) => r.types),
  });
}
