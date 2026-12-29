"use client";

import { Suspense, useMemo, useState } from "react";
import { usePageTab } from "@/components/page-tabs";
import { Inbox, Search, X, ArrowLeft, ArrowRight } from "lucide-react";

import { RequestStatusBadge } from "@/components/personal-budget-request";
import { useJoinRequests } from "@/hooks/use-api";
import { useMyPersonalRequests } from "@/hooks/use-personal-budget-requests";
import { money } from "@/lib/model-budgets";
import type { PersonalRequest } from "@/lib/personal-budget-requests";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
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
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { RequestType, TeamJoinRequest } from "@/types";
import { useTranslations } from "next-intl";
import { useLocaleTag, parseServerDate } from "@/lib/locale";

/** Requests to teams, and those for the personal budget, which stand under "Personal" in place of a team. */
type MyRequest = Omit<TeamJoinRequest, "status"> & { status: PersonalRequest["status"]; personal?: PersonalRequest };

function useAllMyRequests() {
  const t = useTranslations("personalRequests");
  const team = useJoinRequests(undefined, undefined, true);
  const personal = useMyPersonalRequests();
  const label = t("personal");
  const data = useMemo((): MyRequest[] | undefined => {
    if (!team.data && !personal.data) return undefined;
    const own = (personal.data?.requests ?? []).map(
      (x): MyRequest => ({
        id: x.id,
        requester_id: x.user_id,
        team_id: "",
        team_alias: label,
        request_type: "budget",
        requested_budget: x.budget,
        requested_duration_days: null,
        message: x.message,
        status: x.status,
        reviewed_by: x.reviewed_by,
        review_comment: x.comment,
        created_at: x.created_at,
        updated_at: x.reviewed_at ?? x.created_at,
        personal: x,
      }),
    );
    const time = (x: MyRequest) => parseServerDate(x.created_at).getTime();
    return [...(team.data ?? []), ...own].sort((a, b) => time(b) - time(a));
  }, [team.data, personal.data, label]);
  return { data, isLoading: team.isLoading || personal.isLoading, isError: team.isError || personal.isError };
}

function TypeBadge({ type }: { type: RequestType }) {
  const t = useTranslations("requests");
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

function MyRequestsPage() {
  const localeTag = useLocaleTag();
  const { data: requests, isLoading, isError } = useAllMyRequests();
  const [statusTab, setStatusTab] = usePageTab(["all","pending","approved","rejected"],"all");
  const [searchQuery, setSearchQuery] = useState("");
  const [detailRequest, setDetailRequest] = useState<MyRequest | null>(null);
  const [page, setPage] = useState(1);
  const pageSize = 20;
  const t = useTranslations("requests");
  const tp = useTranslations("personalRequests");
  const tl = useTranslations("subjectLimits");

  const filteredRequests = useMemo(() => {
    if (!requests) return [];
    return requests.filter((req) => {
      if (statusTab !== "all" && req.status !== statusTab) return false;
      if (searchQuery) {
        const q = searchQuery.toLowerCase();
        const team = (req.team_alias || req.team_id).toLowerCase();
        if (!team.includes(q)) return false;
      }
      return true;
    });
  }, [requests, statusTab, searchQuery]);

  // Reset page when filters change
  const totalPages = Math.max(1, Math.ceil(filteredRequests.length / pageSize));
  const safePageValue = Math.min(page, totalPages);
  const pageRequests = filteredRequests.slice((safePageValue - 1) * pageSize, safePageValue * pageSize);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold">{t("title")}</h1>
        <p className="text-muted-foreground mt-1">
          {t("subtitle")}
        </p>
      </div>

      {isError && (
        <div className="rounded-lg border border-destructive/50 bg-destructive/10 p-4 text-sm text-destructive">
          {t("loadError")}
        </div>
      )}

      <div className="flex items-center gap-3 flex-wrap">
        <div className="relative flex-1 max-w-xs">
          <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 size-3.5 text-muted-foreground" />
          <Input
            placeholder={t("searchPlaceholder")}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="pl-8 h-9"
          />
        </div>
        {searchQuery && (
          <Button variant="ghost" size="sm" onClick={() => setSearchQuery("")}>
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

      <Tabs value={statusTab} onValueChange={(v) => { setStatusTab(v); setPage(1); }}>
        <TabsList>
          <TabsTrigger value="all">{t("tabAll")}</TabsTrigger>
          <TabsTrigger value="pending">{t("statusPending")}</TabsTrigger>
          <TabsTrigger value="approved">{t("statusApproved")}</TabsTrigger>
          <TabsTrigger value="rejected">{t("statusRejected")}</TabsTrigger>
        </TabsList>

        <TabsContent value={statusTab} className="mt-4">
          {isLoading ? (
            <div className="space-y-3">
              {Array.from({ length: 3 }).map((_, i) => (
                <div key={i} className="flex gap-4">
                  <div className="h-8 flex-1 animate-pulse rounded bg-muted" />
                  <div className="h-8 w-24 animate-pulse rounded bg-muted" />
                  <div className="h-8 w-20 animate-pulse rounded bg-muted" />
                </div>
              ))}
            </div>
          ) : filteredRequests.length > 0 ? (
            <>
            <div className="rounded-lg border">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t("colType")}</TableHead>
                    <TableHead>{t("colTeam")}</TableHead>
                    <TableHead>{t("colContent")}</TableHead>
                    <TableHead>{t("colStatus")}</TableHead>
                    <TableHead>{t("colRequestedAt")}</TableHead>
                    <TableHead>{t("colReviewedBy")}</TableHead>
                    <TableHead>{t("colReviewComment")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {pageRequests.map((req) => (
                    <TableRow key={req.id}>
                      <TableCell>
                        <TypeBadge type={(req.request_type ?? "join") as RequestType} />
                      </TableCell>
                      <TableCell className="font-medium">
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
                              {req.personal && ` · ${tl(req.personal.once ? "once" : "forGood")}`}
                              {req.message && ` - ${req.message}`}
                            </span>
                          ) : (
                            req.message || "-"
                          )}
                        </button>
                      </TableCell>
                      <TableCell>
                        <RequestStatusBadge status={req.status} />
                      </TableCell>
                      <TableCell className="text-sm text-muted-foreground">
                        {formatDate(req.created_at, localeTag)}
                      </TableCell>
                      <TableCell className="text-sm text-muted-foreground">
                        {req.status !== "pending" && req.reviewed_by ? (
                          <span>
                            {req.reviewed_by}
                            <span className="text-muted-foreground/60"> · {formatDate(req.updated_at, localeTag)}</span>
                          </span>
                        ) : (
                          "-"
                        )}
                      </TableCell>
                      <TableCell className="max-w-[200px]">
                        <button
                          type="button"
                          className="block w-full text-left truncate text-sm text-muted-foreground hover:text-foreground cursor-pointer"
                          onClick={() => setDetailRequest(req)}
                        >
                          {req.review_comment || "-"}
                        </button>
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
            </>
          ) : (
            <div className="flex flex-col items-center justify-center rounded-lg border border-dashed py-12 text-center">
              <Inbox className="size-10 text-muted-foreground mb-3" />
              <p className="text-muted-foreground">
                {searchQuery ? t("emptySearch") : t("empty")}
              </p>
            </div>
          )}
        </TabsContent>
      </Tabs>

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
                <span className="text-muted-foreground">{t("colTeam")}</span>
                <span className="font-medium">{detailRequest.team_alias || detailRequest.team_id}</span>
                <span className="text-muted-foreground">{t("colStatus")}</span>
                <span><RequestStatusBadge status={detailRequest.status} /></span>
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
                      {detailRequest.personal
                        ? tl(detailRequest.personal.once ? "once" : "forGood")
                        : detailRequest.requested_duration_days
                          ? t("budgetDurationDays", { days: detailRequest.requested_duration_days })
                          : t("budgetDurationPermanent")}
                    </span>
                    {detailRequest.personal?.approved && (
                      <>
                        <span className="text-muted-foreground">{tp("given")}</span>
                        <span className="font-medium">
                          {money(detailRequest.personal.approved.budget)} · {tl(detailRequest.personal.approved.once ? "once" : "forGood")}
                        </span>
                      </>
                    )}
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
    </div>
  );
}

export default function Page(){return <Suspense><MyRequestsPage /></Suspense>;}
