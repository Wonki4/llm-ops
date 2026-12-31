"use client";

import { use } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Loader2, ArrowLeft, Ban, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { elapsed, parseServerDate, second } from "@/lib/format";
import { useLocaleTag } from "@/lib/locale";
import { useBenchmark, useCancelBenchmark, useDeleteBenchmark } from "@/hooks/use-api";
import { useAsk } from "@/components/confirm-dialog";
import { CacheResults, PerformanceResults, experimentOf } from "@/components/benchmark-cache";
import { BenchmarkWorkloadSummary } from "@/components/benchmark-workload-summary";
import { BenchmarkStatusBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";


function JsonBlock({ value }: { value: unknown }) {
  if (value == null) {
    return <p className="text-sm text-muted-foreground">-</p>;
  }
  return (
    <pre className="text-xs bg-muted/50 rounded-md p-3 overflow-x-auto whitespace-pre-wrap break-words">
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

export default function AdminBenchmarkDetailPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const { id } = use(params);
  const listState = use(searchParams);
  const t = useTranslations("adminBenchmarks");
  const te = useTranslations("benchExperiment");
  const localeTag = useLocaleTag();

  const { data: run, isLoading, dataUpdatedAt } = useBenchmark(id);
  const listParams = new URLSearchParams();
  for (const key of ["q", "experiment", "status", "page"]) {
    if (typeof listState[key] === "string") listParams.set(key, listState[key]);
  }
  if (run) listParams.set("model", run.model_name);
  const listHref = `/admin/benchmarks?${listParams}`;
  const tv = useTranslations("recipeValidation");
  const cancelMutation = useCancelBenchmark();
  const ask = useAsk();

  const canCancel = run && !run.validation_id && (run.status === "pending" || run.status === "running");

  const handleCancel = () => {
    if (!run) return;
    ask("cancelBenchmark", {}, async () => {
      await cancelMutation.mutateAsync(run.id);
      toast.success(t("cancelSuccess"));
    });
  };

  const router = useRouter();
  const deleteMutation = useDeleteBenchmark();
  const handleDelete = () => {
    if (!run) return;
    ask("deleteBenchmark", { name: run.label || run.model_name }, async () => {
      await deleteMutation.mutateAsync(run.id);
      toast.success(t("deleteSuccess"));
      router.push(listHref);
    });
  };

  if (isLoading || !run) {
    return (
      <div className="flex items-center justify-center py-20">
        <Loader2 className="size-6 animate-spin text-muted-foreground" />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <Link
            href={listHref}
            className="text-sm text-muted-foreground hover:text-foreground inline-flex items-center gap-1"
          >
            <ArrowLeft className="size-3.5" />
            {t("backToList")}
          </Link>
          <h1 className="text-2xl font-bold mt-2 flex items-center gap-3">
            {run.model_name}
            <BenchmarkStatusBadge status={run.status} />
          </h1>
          {run.label && (
            <p className="text-sm text-muted-foreground mt-1">
              {t("colLabel")}: <span className="text-foreground font-medium">{run.label}</span>
            </p>
          )}
          <p className="text-sm text-muted-foreground mt-1 font-mono">
            {run.result?.runner === "portal" ? te("portalRunner") : run.tool} · {run.kind} · {run.id}
          </p>
          <div className="mt-3"><BenchmarkWorkloadSummary run={run} /></div>
        </div>
        <div className="flex items-center gap-2">
          {run.kind !== "accuracy" && <Button asChild variant="outline" size="sm"><Link href={`/admin/benchmarks/new?from=${run.id}`}>{te("rerun")}</Link></Button>}
          {canCancel && (
            <Button
              variant="outline"
              size="sm"
              onClick={handleCancel}
              disabled={cancelMutation.isPending}
            >
              <Ban className="size-4 mr-1" />
              {t("cancel")}
            </Button>
          )}
          <Button
            variant="outline"
            size="sm"
            className="text-destructive hover:text-destructive"
            onClick={handleDelete}
            disabled={deleteMutation.isPending || !!run.validation_id}
          >
            <Trash2 className="size-4 mr-1" />
            {t("delete")}
          </Button>
        </div>
      </div>

      {run.validation_id && <Link href={`/admin/benchmarks/validations/${run.validation_id}`} className="block rounded-md border p-3 text-sm underline">{tv("parentJob")}</Link>}
      {experimentOf(run) === "prefix_cache" && <CacheResults run={run}/>}
      {experimentOf(run) === "performance" && <PerformanceResults run={run}/>}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">{t("overview")}</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          <Row label={t("createdBy")} value={run.created_by} />
          <Row
            label={t("createdAt")}
            value={second(run.created_at)}
          />
          <Row
            label={t("startedAt")}
            value={second(run.started_at)}
          />
          <Row
            label={t("finishedAt")}
            value={second(run.finished_at)}
          />
          <Row
            label={t("duration")}
            value={run.started_at ? elapsed(((run.finished_at ? parseServerDate(run.finished_at).getTime() : dataUpdatedAt) - parseServerDate(run.started_at).getTime()) / 1000, localeTag) : "-"}
          />
          <Separator />
          <Row label={t("k8sJob")} value={run.k8s_job_name ?? "-"} mono />
          <Row label={t("k8sNamespace")} value={run.k8s_namespace ?? "-"} mono />
        </CardContent>
      </Card>

      {run.note && (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">{t("note")}</CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-sm whitespace-pre-wrap break-words">{run.note}</p>
          </CardContent>
        </Card>
      )}

      {run.serving_snapshot && (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">{t("serving")}</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2 text-sm">
            <Row label={t("engine")} value={run.serving_snapshot.engine ?? "-"} />
            <Row label={t("image")} value={run.serving_snapshot.image ?? "-"} mono />
            <Row label={t("colModel")} value={run.serving_snapshot.model_path} mono />
            <Row
              label="GPU"
              value={
                run.serving_snapshot.resources
                  ? `${run.serving_snapshot.resources.gpu_count}× ${
                      run.serving_snapshot.node_selector?.["gpu-type"] ??
                      run.serving_snapshot.resources.gpu_resource_key
                    }`
                  : "-"
              }
            />
            <Row
              label="CPU"
              value={
                run.serving_snapshot.resources?.cpu_limit ??
                run.serving_snapshot.resources?.cpu_request ??
                "-"
              }
            />
            <Row
              label={t("memory")}
              value={
                run.serving_snapshot.resources?.memory_limit ??
                run.serving_snapshot.resources?.memory_request ??
                "-"
              }
            />
            {run.serving_snapshot.vllm_extra_args.length > 0 && (
              <Row label={t("engineArgs")} value={run.serving_snapshot.vllm_extra_args.join(" ")} mono />
            )}
          </CardContent>
        </Card>
      )}

      <details className="rounded-lg border p-4"><summary className="cursor-pointer text-sm">{te("raw")}</summary>
        <div className="mt-4 space-y-4">
      <Card>
        <CardHeader>
          <CardTitle className="text-base">{t("params")}</CardTitle>
        </CardHeader>
        <CardContent>
          <JsonBlock value={run.params} />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">{t("result")}</CardTitle>
        </CardHeader>
        <CardContent>
          {run.status === "pending" || run.status === "running" ? (
            <p className="text-sm text-muted-foreground inline-flex items-center gap-2">
              <Loader2 className="size-3.5 animate-spin" />
              {t("pendingResult")}
            </p>
          ) : (
            <JsonBlock value={run.result} />
          )}
        </CardContent>
      </Card>

        </div>
      </details>
      {run.error_message && (
        <Card>
          <CardHeader>
            <CardTitle className="text-base text-red-600 dark:text-red-400">
              {t("error")}
            </CardTitle>
          </CardHeader>
          <CardContent>
            <pre className="text-xs bg-red-50 dark:bg-red-900/20 text-red-800 dark:text-red-300 rounded-md p-3 overflow-x-auto whitespace-pre-wrap break-words">
              {run.error_message}
            </pre>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

function Row({
  label,
  value,
  mono,
}: {
  label: string;
  value: string;
  mono?: boolean;
}) {
  return (
    <div className="flex justify-between gap-3">
      <span className="text-muted-foreground">{label}</span>
      <span className={mono ? "font-mono text-xs break-all" : "text-right break-all"}>
        {value}
      </span>
    </div>
  );
}
