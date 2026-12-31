"use client";

import { Suspense, useState, useMemo } from "react";
import { useSearchParams } from "next/navigation";
import { Inbox, Search, X, ArrowLeft, ArrowRight } from "lucide-react";
import { toast } from "sonner";

import {
  useJoinRequests,
  useApproveRequest,
  useRejectRequest,
  useRequesterHistory,
  useMe,
  useBulkReview,
} from "@/hooks/use-api";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { SearchInput } from "@/components/search-input";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import type { TeamJoinRequest, JoinRequestStatus, RequestType } from "@/types";
import { useTranslations } from "next-intl";
import { useLocaleTag, parseServerDate } from "@/lib/locale";
import type { BulkItemResult, BulkProgress } from "@/lib/bulk-review";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { PersonalBudgetRequests } from "@/components/personal-budget-requests-admin";
import { usePersonalRequests } from "@/hooks/use-personal-budget-requests";

function StatusBadge({ status }: { status: JoinRequestStatus }) {
  const t = useTranslations("adminRequests");
  const styles: Record<JoinRequestStatus, string> = {
    pending:
      "bg-yellow-100 text-yellow-700 dark:bg-yellow-900/30 dark:text-yellow-400",
    approved:
      "bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-400",
    rejected: "bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-400",
  };
  const STATUS_LABELS: Record<JoinRequestStatus, string> = {
    pending: t("statusPending"),
    approved: t("statusApproved"),
    rejected: t("statusRejected"),
  };
  return <Badge className={styles[status]}>{STATUS_LABELS[status]}</Badge>;
}

function TypeBadge({ type }: { type: RequestType }) {
  const t = useTranslations("adminRequests");
  const styles: Record<RequestType, string> = {
    join: "bg-blue-100 text-blue-700 dark:bg-blue-900/30 dark:text-blue-400",
    budget: "bg-purple-100 text-purple-700 dark:bg-purple-900/30 dark:text-purple-400",
  };
  const TYPE_LABELS: Record<RequestType, string> = {
    join: t("typeJoin"),
    budget: t("typeBudget"),
  };
  return <Badge className={styles[type]}>{TYPE_LABELS[type]}</Badge>;
}

function formatDate(dateStr: string, localeTag: string) {
  return parseServerDate(dateStr).toLocaleDateString(localeTag, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
}

function TableSkeleton() {
  return (
    <div className="space-y-3">
      {Array.from({ length: 5 }).map((_, i) => (
        <div key={i} className="flex gap-4">
          <div className="h-8 flex-1 animate-pulse rounded bg-muted" />
          <div className="h-8 w-24 animate-pulse rounded bg-muted" />
          <div className="h-8 w-32 animate-pulse rounded bg-muted" />
          <div className="h-8 w-16 animate-pulse rounded bg-muted" />
          <div className="h-8 w-24 animate-pulse rounded bg-muted" />
          <div className="h-8 w-28 animate-pulse rounded bg-muted" />
        </div>
      ))}
    </div>
  );
}

function RequesterHistorySection({ requestId }: { requestId: string | null }) {
  const t = useTranslations("adminRequests");
  const td = useTranslations("teamDetail");
  const localeTag = useLocaleTag();
  const { data, isLoading } = useRequesterHistory(requestId);

  const boostStatus: Record<string, string> = {
    active: td("boostStatusActive"),
    reverted: td("boostStatusReverted"),
    cancelled: td("boostStatusCancelled"),
  };

  if (isLoading) {
    return <p className="text-xs text-muted-foreground">{t("historyLoading")}</p>;
  }
  if (!data || (data.requests.length === 0 && data.boosts.length === 0)) {
    return <p className="text-xs text-muted-foreground">{t("historyEmpty")}</p>;
  }
  return (
    <div className="max-h-48 space-y-2 overflow-y-auto rounded-md border p-3 text-xs">
      <p className="font-medium">{t("historyTitle")}</p>
      {data.requests.length > 0 && (
        <div>
          <p className="text-muted-foreground mb-1">{t("historyRequests")}</p>
          {data.requests.map((r) => (
            <div key={r.id} className="flex items-center justify-between gap-2 py-0.5">
              <span className="font-mono">
                ${r.requested_budget?.toFixed(2)}
                {" · "}
                {r.requested_duration_days
                  ? t("budgetDurationDays", { days: r.requested_duration_days })
                  : t("budgetDurationPermanent")}
              </span>
              <span className="flex items-center gap-2 text-muted-foreground">
                {r.created_at ? formatDate(r.created_at, localeTag) : "-"}
                <StatusBadge status={r.status} />
              </span>
            </div>
          ))}
        </div>
      )}
      {data.boosts.length > 0 && (
        <div>
          <p className="text-muted-foreground mb-1">{t("historyBoosts")}</p>
          {data.boosts.map((b) => (
            <div key={b.id} className="flex items-center justify-between gap-2 py-0.5">
              <span className="font-mono">
                ${b.original_max_budget} → ${b.boost_max_budget}
              </span>
              <span className="text-muted-foreground">
                {b.created_at ? formatDate(b.created_at, localeTag) : "-"}
                {" · "}
                {boostStatus[b.status] ?? b.status}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/** How many requests of a kind wait for an answer, beside its name. */
function Waiting({ count = 0 }: { count?: number }) {
  const t = useTranslations("adminRequests");
  if (!count) return null;
  return (
    <span className="rounded-full bg-primary px-1.5 text-xs text-primary-foreground tabular-nums">
      <span className="sr-only">{t("statusPending")} </span>
      {count}
    </span>
  );
}

const PersonalWaiting = () => <Waiting count={usePersonalRequests({ status: "pending", search: "", page: 1 }, 1).data?.waiting} />;

// The buttons stay in sight where the table is wider than the screen. The rows are opaque for that, and the
// line is drawn as a box of its own: a border of the cell would scroll away with the table.
const ROW = "bg-background hover:bg-muted";
const ACTIONS = "sticky right-0 bg-inherit before:absolute before:inset-y-0 before:left-0 before:w-px before:bg-border";

function AdminRequestsPage() {
  const localeTag = useLocaleTag();
  const { data: requests, isLoading, isError } = useJoinRequests();
  const approveRequest = useApproveRequest();
  const rejectRequest = useRejectRequest();
  const t = useTranslations("adminRequests");
  const tc = useTranslations("common");

  const params=useSearchParams();
  const statusTab=["all","approved","rejected"].includes(params.get("status")||"")?params.get("status")!:"pending";
  // Team administrators do not set the values of people.
  const isSuperUser=useMe().data?.role==="super_user";
  const typeTab=params.get("type")==="personal"&&isSuperUser?"personal":params.get("type")==="budget"?"budget":"join";
  const searchQuery=params.get("q")||"";
  // Typing replaces the address, a choice can be taken back.
  function change(updates:Record<string,string>,replace=false){const url=new URL(window.location.href);Object.entries(updates).forEach(([k,v])=>url.searchParams.set(k,v));window.history[replace?"replaceState":"pushState"](null,"",url);}
  const setStatusTab=(status:string)=>change({status,page:"1"});
  const setTypeTab=(type:string)=>change({type,page:"1"});
  const [dialogOpen, setDialogOpen] = useState(false);
  const [dialogAction, setDialogAction] = useState<"approve" | "reject">(
    "approve",
  );
  const [selectedRequest, setSelectedRequest] =
    useState<TeamJoinRequest | null>(null);
  const [detailRequest, setDetailRequest] = useState<TeamJoinRequest | null>(null);
  const page=Math.max(1,Number(params.get("page"))||1);
  const setPage=(value:number|((previous:number)=>number))=>change({page:String(typeof value === "function" ? value(page):value)});
  const pageSize = 20;
  const [comment, setComment] = useState("");

  const { run: runBulkReview } = useBulkReview();
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [bulkOpen, setBulkOpen] = useState(false);
  const [bulkAction, setBulkAction] = useState<"approve" | "reject">("approve");
  const [bulkComment, setBulkComment] = useState("");
  const [bulkRunning, setBulkRunning] = useState(false);
  const [bulkProgress, setBulkProgress] = useState<BulkProgress | null>(null);
  const [bulkResults, setBulkResults] = useState<BulkItemResult[] | null>(null);
  const [bulkBatchCount, setBulkBatchCount] = useState(0);

  const filteredRequests = useMemo(() => {
    if (!requests) return [];
    return requests.filter((req) => {
      const statusMatch = statusTab === "all" || req.status === statusTab;
      const typeMatch = (req.request_type ?? "join") === typeTab;
      if (!statusMatch || !typeMatch) return false;
      if (searchQuery) {
        const q = searchQuery.toLowerCase();
        const requester = req.requester_id.toLowerCase();
        const team = (req.team_alias || req.team_id).toLowerCase();
        if (!requester.includes(q) && !team.includes(q)) return false;
      }
      return true;
    });
  }, [requests, statusTab, typeTab, searchQuery]);

  const totalPages = Math.max(1, Math.ceil(filteredRequests.length / pageSize));
  const safePageValue = Math.min(page, totalPages);
  const pageRequests = filteredRequests.slice((safePageValue - 1) * pageSize, safePageValue * pageSize);

  const requestById = useMemo(
    () => new Map((requests ?? []).map((r) => [r.id, r] as const)),
    [requests],
  );
  const pendingPageIds = useMemo(
    () => pageRequests.filter((r) => r.status === "pending").map((r) => r.id),
    [pageRequests],
  );
  const allPagePendingSelected =
    pendingPageIds.length > 0 && pendingPageIds.every((id) => selectedIds.has(id));
  const somePagePendingSelected = pendingPageIds.some((id) => selectedIds.has(id));

  const selectedReqs = useMemo(
    () => (requests ?? []).filter((r) => selectedIds.has(r.id)),
    [requests, selectedIds],
  );
  const bulkBudgetCount = selectedReqs.filter(
    (r) => (r.request_type ?? "join") === "budget",
  ).length;
  const bulkJoinCount = selectedReqs.length - bulkBudgetCount;

  function toggleOne(id: string, checked: boolean) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  }
  function toggleAllPage(checked: boolean) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (checked) pendingPageIds.forEach((id) => next.add(id));
      else pendingPageIds.forEach((id) => next.delete(id));
      return next;
    });
  }
  function openBulk(action: "approve" | "reject") {
    setBulkAction(action);
    setBulkComment("");
    setBulkProgress(null);
    setBulkResults(null);
    setBulkOpen(true);
  }
  async function runBulk() {
    const ids = [...selectedIds];
    if (ids.length === 0) return;
    setBulkBatchCount(ids.length);
    setBulkRunning(true);
    setBulkResults(null);
    setBulkProgress({ total: ids.length, done: 0, results: [] });
    try {
      const results = await runBulkReview(
        bulkAction,
        ids,
        bulkComment,
        (p) => setBulkProgress(p),
      );
      setBulkResults(results);
      // Drop succeeded from the selection; keep failures selected for retry.
      setSelectedIds(new Set(results.filter((r) => !r.ok).map((r) => r.id)));
    } finally {
      // Always release the run lock so the dialog can never stay uncloseable,
      // even if the batch runner unexpectedly rejects.
      setBulkRunning(false);
    }
  }

  const bulkActionLabel = (a: "approve" | "reject") =>
    a === "approve" ? t("statusApproved") : t("statusRejected");

  function openActionDialog(
    request: TeamJoinRequest,
    action: "approve" | "reject",
  ) {
    setSelectedRequest(request);
    setDialogAction(action);
    setComment("");
    setDialogOpen(true);
  }

  function handleConfirm() {
    if (!selectedRequest) return;

    const mutation =
      dialogAction === "approve" ? approveRequest : rejectRequest;

    mutation.mutate(
      {
        requestId: selectedRequest.id,
        body: comment.trim() ? { comment: comment.trim() } : undefined,
      },
      {
        onSuccess: () => {
          toast.success(t("processSuccess"));
          setDialogOpen(false);
          setSelectedRequest(null);
        },
        onError: (error) => {
          const msg =
            error instanceof Error
              ? error.message
              : t("processError");
          toast.error(msg);
        },
      },
    );
  }

  const isPending = approveRequest.isPending || rejectRequest.isPending;
  const waiting = (type: RequestType) => requests?.filter((r) => r.status === "pending" && (r.request_type ?? "join") === type).length;
  const reqType = (selectedRequest?.request_type ?? "join") as RequestType;
  const TYPE_LABELS: Record<RequestType, string> = {
    join: t("typeJoin"),
    budget: t("typeBudget"),
  };

  const header = (
    <div>
      <h1 className="text-2xl font-bold">{t("title")}</h1>
      <p className="text-muted-foreground mt-1">
        {t("subtitle")}
      </p>
    </div>
  );
  const typeTabs = (
    <Tabs value={typeTab} onValueChange={setTypeTab}>
      <TabsList>
        <TabsTrigger value="join">{t("typeJoin")}<Waiting count={waiting("join")} /></TabsTrigger>
        <TabsTrigger value="budget">{t("typeBudget")}<Waiting count={waiting("budget")} /></TabsTrigger>
        {isSuperUser && <TabsTrigger value="personal">{t("typePersonal")}<PersonalWaiting /></TabsTrigger>}
      </TabsList>
    </Tabs>
  );
  if (typeTab === "personal") return <div className="space-y-6">{header}<PersonalBudgetRequests tabs={typeTabs} /></div>;

  return (
    <div className="space-y-6">
      {header}

      {/* Error state */}
      {isError && (
        <div className="rounded-lg border border-destructive/50 bg-destructive/10 p-4 text-sm text-destructive">
          {t("loadError")}
        </div>
      )}

      {/* Filters */}
      <div className="flex items-center gap-4 flex-wrap">
        <div className="relative min-w-48 flex-1 max-w-xs">
          <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 size-3.5 text-muted-foreground" />
          <SearchInput
            placeholder={t("searchPlaceholder")}
            value={searchQuery}
            onSearch={(q) => change({ q, page: "1" }, true)}
            className="pl-8 h-9"
          />
        </div>
        {typeTabs}
        {(searchQuery || typeTab !== "join") && (
          <Button variant="ghost" size="sm" onClick={() => change({ q: "", type: "join", page: "1" })}>
            <X className="size-3.5 mr-1" />
            {t("clearSearch")}
          </Button>
        )}
        {requests && (
          <span className="text-sm text-muted-foreground ml-auto">
            {t("countSummary", { filtered: filteredRequests.length, total: requests.length })}
          </span>
        )}
      </div>

      {selectedIds.size > 0 && (
        <div className="flex items-center gap-3 rounded-lg border bg-muted/40 px-4 py-2">
          <span className="text-sm font-medium">
            {t("bulkSelectedCount", { count: selectedIds.size })}
          </span>
          <div className="ml-auto flex items-center gap-2">
            <Button
              size="sm"
              className="bg-green-700 text-white hover:bg-green-800"
              onClick={() => openBulk("approve")}
            >
              {t("bulkApprove")}
            </Button>
            <Button size="sm" variant="destructive" onClick={() => openBulk("reject")}>
              {t("bulkReject")}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setSelectedIds(new Set())}
            >
              {t("clearSelection")}
            </Button>
          </div>
        </div>
      )}

      {/* Status tabs + Table */}
      <div>
        <FormSelect aria-label={t("colStatus")} value={statusTab} onValueChange={selectedValue=>setStatusTab(selectedValue)}>
          <FormSelectItem value="all">{t("tabAll")}</FormSelectItem><FormSelectItem value="pending">{t("statusPending")}</FormSelectItem><FormSelectItem value="approved">{t("statusApproved")}</FormSelectItem><FormSelectItem value="rejected">{t("statusRejected")}</FormSelectItem>
        </FormSelect>
        <div className="mt-4">
          {isLoading ? (
            <TableSkeleton />
          ) : filteredRequests.length > 0 ? (
            <>
            <div className="rounded-lg border">
              <Table>
                <TableHeader>
                  <TableRow className={ROW}>
                    <TableHead className="w-8">
                      <input
                        type="checkbox"
                        aria-label={t("selectAll")}
                        className="size-4 cursor-pointer"
                        checked={allPagePendingSelected}
                        ref={(el) => {
                          if (el)
                            el.indeterminate =
                              somePagePendingSelected && !allPagePendingSelected;
                        }}
                        onChange={(e) => toggleAllPage(e.target.checked)}
                      />
                    </TableHead>
                    <TableHead>{t("colType")}</TableHead>
                    <TableHead>{t("colRequester")}</TableHead>
                    <TableHead>{t("colTeam")}</TableHead>
                    <TableHead>{t("colContent")}</TableHead>
                    <TableHead>{t("colStatus")}</TableHead>
                    <TableHead>{t("colRequestedAt")}</TableHead>
                    <TableHead>{t("colReviewedBy")}</TableHead>
                    <TableHead className={ACTIONS}>{t("colAction")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {pageRequests.map((req) => (
                    <TableRow key={req.id} className={ROW}>
                      <TableCell className="w-8">
                        {req.status === "pending" ? (
                          <input
                            type="checkbox"
                            aria-label={req.requester_id}
                            className="size-4 cursor-pointer"
                            checked={selectedIds.has(req.id)}
                            onChange={(e) => toggleOne(req.id, e.target.checked)}
                          />
                        ) : null}
                      </TableCell>
                      <TableCell>
                        <TypeBadge type={(req.request_type ?? "join") as RequestType} />
                      </TableCell>
                      <TableCell className="font-medium">
                        {req.requester_id}
                      </TableCell>
                      <TableCell>
                        {req.team_alias || req.team_id}
                      </TableCell>
                      <TableCell className="max-w-[200px]">
                        <button
                          type="button"
                          className="block w-full text-left truncate text-sm text-muted-foreground hover:text-foreground cursor-pointer"
                          onClick={() => setDetailRequest(req)}
                        >
                          {(req.request_type ?? "join") === "budget" ? (
                            <span className="font-medium text-purple-700 dark:text-purple-400">
                              ${req.requested_budget?.toFixed(2)}
                              {" · "}
                              {req.requested_duration_days
                                ? t("budgetDurationDays", { days: req.requested_duration_days })
                                : t("budgetDurationPermanent")}
                              {req.message && ` - ${req.message}`}
                            </span>
                          ) : (
                            req.message || "-"
                          )}
                        </button>
                      </TableCell>
                      <TableCell>
                        <StatusBadge status={req.status} />
                      </TableCell>
                      <TableCell>{formatDate(req.created_at, localeTag)}</TableCell>
                      <TableCell className="text-sm text-muted-foreground">
                        {req.status !== "pending" && req.reviewed_by ? (
                          <span>
                            {req.reviewed_by}
                            <span> · {formatDate(req.updated_at, localeTag)}</span>
                          </span>
                        ) : (
                          "-"
                        )}
                      </TableCell>
                      <TableCell className={ACTIONS}>
                        {req.status === "pending" ? (
                          <div className="flex gap-2">
                            <Button
                              size="xs"
                              className="bg-green-700 text-white hover:bg-green-800"
                              onClick={() =>
                                openActionDialog(req, "approve")
                              }
                            >
                              {t("statusApproved")}
                            </Button>
                            <Button
                              size="xs"
                              variant="destructive"
                              onClick={() =>
                                openActionDialog(req, "reject")
                              }
                            >
                              {t("statusRejected")}
                            </Button>
                          </div>
                        ) : (
                          <span className="text-muted-foreground text-sm">
                            -
                          </span>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
            {totalPages > 1 && (
              <div className="flex items-center justify-between mt-4">
                <p className="text-sm text-muted-foreground">
                  {t("paginationSummary", {
                    total: filteredRequests.length,
                    from: (safePageValue - 1) * pageSize + 1,
                    to: Math.min(safePageValue * pageSize, filteredRequests.length),
                  })}
                </p>
                <div className="flex items-center gap-2">
                  <Button variant="outline" size="sm" disabled={safePageValue <= 1} onClick={() => setPage((p) => p - 1)}>
                    <ArrowLeft className="size-4" />
                    {t("prevPage")}
                  </Button>
                  <span className="text-sm text-muted-foreground">{safePageValue} / {totalPages}</span>
                  <Button variant="outline" size="sm" disabled={safePageValue >= totalPages} onClick={() => setPage((p) => p + 1)}>
                    {t("nextPage")}
                    <ArrowRight className="size-4" />
                  </Button>
                </div>
              </div>
            )}
          </>) : (
            <div className="flex flex-col items-center justify-center rounded-lg border border-dashed py-12 text-center">
              <Inbox className="size-10 text-muted-foreground mb-3" />
              <p className="text-muted-foreground">
                {t(searchQuery || statusTab !== "pending" ? "noneFound" : "empty")}
              </p>
            </div>
          )}
        </div>
      </div>

      {/* Detail Modal */}
      <Dialog open={!!detailRequest} onOpenChange={(open) => !open && setDetailRequest(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("detailTitle")}</DialogTitle>
          </DialogHeader>
          {detailRequest && (
            <div className="space-y-3 text-sm overflow-hidden">
              <div className="grid grid-cols-[80px_1fr] gap-2 min-w-0">
                <span className="text-muted-foreground">{t("colType")}</span>
                <span><TypeBadge type={(detailRequest.request_type ?? "join") as RequestType} /></span>
                <span className="text-muted-foreground">{t("colRequester")}</span>
                <span className="font-medium">{detailRequest.requester_id}</span>
                <span className="text-muted-foreground">{t("colTeam")}</span>
                <span className="font-medium">{detailRequest.team_alias || detailRequest.team_id}</span>
                <span className="text-muted-foreground">{t("colStatus")}</span>
                <span><StatusBadge status={detailRequest.status} /></span>
                <span className="text-muted-foreground">{t("colRequestedAt")}</span>
                <span>{formatDate(detailRequest.created_at, localeTag)}</span>
                {(detailRequest.request_type ?? "join") === "budget" && (
                  <>
                    <span className="text-muted-foreground">{t("budgetAmount")}</span>
                    <span className="font-medium text-purple-700 dark:text-purple-400">
                      ${detailRequest.requested_budget?.toFixed(2)}
                    </span>
                    <span className="text-muted-foreground">{t("budgetDuration")}</span>
                    <span className="font-medium">
                      {detailRequest.requested_duration_days
                        ? t("budgetDurationDays", { days: detailRequest.requested_duration_days })
                        : t("budgetDurationPermanent")}
                    </span>
                  </>
                )}
                {detailRequest.status !== "pending" && detailRequest.reviewed_by && (
                  <>
                    <span className="text-muted-foreground">{t("colReviewedBy")}</span>
                    <span className="font-medium">
                      {detailRequest.reviewed_by}
                      <span className="font-normal text-muted-foreground"> · {formatDate(detailRequest.updated_at, localeTag)}</span>
                    </span>
                  </>
                )}
              </div>
              <div>
                <p className="text-muted-foreground mb-1">{t("colContent")}</p>
                <p className="whitespace-pre-wrap break-words rounded-md bg-muted p-3">
                  {detailRequest.message || "-"}
                </p>
              </div>
              {detailRequest.review_comment && (
                <div>
                  <p className="text-muted-foreground mb-1">{t("colReviewComment")}</p>
                  <p className="whitespace-pre-wrap break-words rounded-md bg-muted p-3">
                    {detailRequest.review_comment}
                  </p>
                </div>
              )}
            </div>
          )}
        </DialogContent>
      </Dialog>

      {/* Approve / Reject Confirmation Dialog */}
      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {TYPE_LABELS[reqType]} {dialogAction === "approve" ? t("statusApproved") : t("statusRejected")}
            </DialogTitle>
            <DialogDescription>
              <span className="font-semibold text-foreground">
                {selectedRequest?.requester_id}
              </span>
              {t("confirmDescriptionMiddle")}{" "}
              <span className="font-semibold text-foreground">
                {selectedRequest?.team_alias || selectedRequest?.team_id}
              </span>{" "}
              {t("confirmDescriptionTeamSuffix", { type: TYPE_LABELS[reqType] })}{" "}
              {dialogAction === "approve" ? t("statusApproved") : t("statusRejected")}{t("confirmDescriptionSuffix")}
              {reqType === "budget" && selectedRequest?.requested_budget != null && (
                <>
                  <span className="block mt-1 font-semibold text-purple-700 dark:text-purple-400">
                    {t("budgetAmount")}: ${selectedRequest.requested_budget.toFixed(2)}
                  </span>
                  <span className="block font-medium text-foreground">
                    {t("budgetDuration")}:{" "}
                    {selectedRequest.requested_duration_days
                      ? t("budgetDurationDays", { days: selectedRequest.requested_duration_days })
                      : t("budgetDurationPermanent")}
                  </span>
                </>
              )}
            </DialogDescription>
          </DialogHeader>

          {reqType === "budget" && (
            <RequesterHistorySection
              requestId={dialogOpen ? (selectedRequest?.id ?? null) : null}
            />
          )}

          <div className="space-y-2">
            <Label htmlFor="review-comment">{t("commentLabel")}</Label>
            <textarea
              id="review-comment"
              rows={3}
              value={comment}
              onChange={(e) => setComment(e.target.value)}
              placeholder={t("commentPlaceholder")}
              className="w-full rounded-md border border-input bg-transparent px-3 py-2 text-sm shadow-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
            />
          </div>

          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setDialogOpen(false)}
              disabled={isPending}
            >
              {tc("cancel")}
            </Button>
            <Button
              variant={
                dialogAction === "approve" ? "default" : "destructive"
              }
              onClick={handleConfirm}
              disabled={isPending}
              className={
                dialogAction === "approve"
                  ? "bg-green-700 text-white hover:bg-green-800"
                  : undefined
              }
            >
              {isPending
                ? t("processing")
                : dialogAction === "approve"
                  ? t("statusApproved")
                  : t("statusRejected")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Bulk approve / reject dialog */}
      <Dialog
        open={bulkOpen}
        onOpenChange={(o) => {
          if (!bulkRunning) setBulkOpen(o);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {t("bulkConfirmTitle", {
                action: bulkActionLabel(bulkAction),
                count: bulkResults ? bulkBatchCount : selectedIds.size,
              })}
            </DialogTitle>
            <DialogDescription>
              {bulkResults
                ? ""
                : t("bulkTypeBreakdown", { budget: bulkBudgetCount, join: bulkJoinCount })}
            </DialogDescription>
          </DialogHeader>

          {bulkResults ? (
            <div className="space-y-3 text-sm">
              <p className="font-medium">{t("bulkResultTitle")}</p>
              <p className="text-green-700 dark:text-green-400">
                {t("bulkSucceeded", {
                  count: bulkResults.filter((r) => r.ok).length,
                })}
              </p>
              {bulkResults.some((r) => !r.ok) ? (
                <div className="space-y-1">
                  <p className="font-medium text-destructive">
                    {t("bulkFailedTitle", {
                      count: bulkResults.filter((r) => !r.ok).length,
                    })}
                  </p>
                  <div className="max-h-40 space-y-1 overflow-y-auto rounded-md border p-2 text-xs">
                    {bulkResults
                      .filter((r) => !r.ok)
                      .map((r) => {
                        const req = requestById.get(r.id);
                        return (
                          <div key={r.id} className="flex justify-between gap-2">
                            <span className="font-medium">
                              {req?.requester_id ?? r.id}
                              {req ? ` · ${req.team_alias || req.team_id}` : ""}
                            </span>
                            <span className="text-muted-foreground">{r.error}</span>
                          </div>
                        );
                      })}
                  </div>
                </div>
              ) : (
                <p className="text-muted-foreground">{t("bulkAllSucceeded")}</p>
              )}
            </div>
          ) : (
            <div className="space-y-3">
              {selectedReqs.length > 0 && (
                <div className="max-h-40 space-y-1 overflow-y-auto rounded-md border p-2 text-xs">
                  <p className="font-medium text-muted-foreground">{t("bulkItemsTitle")}</p>
                  {selectedReqs.map((r) => {
                    const isBudget = (r.request_type ?? "join") === "budget";
                    return (
                      <div key={r.id} className="flex items-center justify-between gap-2 py-0.5">
                        <span className="font-medium">
                          {r.requester_id}
                          <span className="text-muted-foreground">
                            {" · "}
                            {r.team_alias || r.team_id}
                          </span>
                        </span>
                        <span className="shrink-0">
                          {isBudget ? (
                            <span className="text-purple-700 dark:text-purple-400">
                              ${r.requested_budget?.toFixed(2)}
                              {" · "}
                              {r.requested_duration_days
                                ? t("budgetDurationDays", { days: r.requested_duration_days })
                                : t("budgetDurationPermanent")}
                            </span>
                          ) : (
                            <span className="text-muted-foreground">{t("typeJoin")}</span>
                          )}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
              {bulkBudgetCount > 0 && (
                <p className="text-xs text-muted-foreground">{t("bulkBudgetCaution")}</p>
              )}
              <div className="space-y-2">
                <Label htmlFor="bulk-comment">{t("commentLabel")}</Label>
                <textarea
                  id="bulk-comment"
                  rows={3}
                  value={bulkComment}
                  onChange={(e) => setBulkComment(e.target.value)}
                  placeholder={t("commentPlaceholder")}
                  disabled={bulkRunning}
                  className="w-full rounded-md border border-input bg-transparent px-3 py-2 text-sm shadow-xs placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
                />
              </div>
              {bulkProgress && (
                <div className="space-y-1">
                  <div className="h-2 w-full overflow-hidden rounded bg-muted">
                    <div
                      className="h-full bg-primary transition-all"
                      style={{
                        width: `${
                          bulkProgress.total
                            ? (bulkProgress.done / bulkProgress.total) * 100
                            : 0
                        }%`,
                      }}
                    />
                  </div>
                  <p className="text-xs text-muted-foreground">
                    {t("bulkProgress", {
                      done: bulkProgress.done,
                      total: bulkProgress.total,
                      failed: bulkProgress.results.filter((r) => !r.ok).length,
                    })}
                  </p>
                </div>
              )}
            </div>
          )}

          <DialogFooter>
            {bulkResults ? (
              <Button onClick={() => setBulkOpen(false)}>{t("bulkClose")}</Button>
            ) : (
              <>
                <Button
                  variant="outline"
                  onClick={() => setBulkOpen(false)}
                  disabled={bulkRunning}
                >
                  {tc("cancel")}
                </Button>
                <Button
                  variant={bulkAction === "approve" ? "default" : "destructive"}
                  onClick={runBulk}
                  disabled={bulkRunning || selectedIds.size === 0}
                  className={
                    bulkAction === "approve"
                      ? "bg-green-700 text-white hover:bg-green-800"
                      : undefined
                  }
                >
                  {bulkRunning ? t("processing") : bulkActionLabel(bulkAction)}
                </Button>
              </>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

export default function Page(){const me=useMe();const t=useTranslations("portalNavigation");if(me.isPending)return <p aria-busy="true">…</p>;if(me.data?.role!=="super_user"&&me.data?.role!=="team_admin")return <p role="alert">{t("adminOnly")}</p>;return <Suspense><AdminRequestsPage /></Suspense>;}
