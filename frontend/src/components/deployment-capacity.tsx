"use client";

import Link from "next/link";
import { useTranslations } from "next-intl";

import { useDeploymentCapacity, useDeploymentCapacityEstimate } from "@/hooks/use-api";
import { countsMessage, scalingNotes } from "@/lib/capacity-scaling";
import { parseServerDate, useLocaleTag } from "@/lib/locale";
import type { CapacityRates, CapacityScaling, DeploymentCapacity, DeploymentCapacityEstimate } from "@/types";
import { BenchmarkWorkloadSummary } from "@/components/benchmark-workload-summary";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

const linkClass = "text-sm text-primary underline-offset-4 hover:underline";
const NUM = "text-right tabular-nums";

function RatesTable({ rows }: { rows: { label: string; cells: [string, string, string] }[] }) {
  const t = useTranslations("deploymentCapacity");
  return (
    <div className="rounded-md border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead />
            <TableHead className="text-right">RPM</TableHead>
            <TableHead className="text-right">{t("colInputTpm")}</TableHead>
            <TableHead className="text-right">{t("colOutputTpm")}</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((row) => (
            <TableRow key={row.label}>
              <TableCell className="text-muted-foreground">{row.label}</TableCell>
              {row.cells.map((cell, i) => <TableCell key={i} className={NUM}>{cell}</TableCell>)}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

const rateCells = (r: CapacityRates): [string, string, string] =>
  [r.rpm.toLocaleString(), r.input_tpm.toLocaleString(), r.output_tpm.toLocaleString()];

const rangeCell = (range: [number, number] | null) =>
  range ? `${range[0].toLocaleString()} ~ ${range[1].toLocaleString()}` : "-";

function Estimate({ estimate }: { estimate: DeploymentCapacityEstimate }) {
  const t = useTranslations("deploymentCapacity");
  const tr = useTranslations("recipeThroughput.reason");
  const s = estimate.scenario;
  // The estimator's own reasons are already worded for the recipe screen.
  const why = estimate.reason === "estimate_failed" ? t("estimateFailed")
    : estimate.reason && tr.has(estimate.reason) ? tr(estimate.reason) : null;
  const basis = {
    replicas: estimate.replicas, input: s.input_tokens.toLocaleString(), output: s.output_tokens.toLocaleString(),
    concurrency: s.concurrency, prefix: s.shared_prefix_percent,
  };
  return (
    <div className="space-y-2 border-t pt-4" data-testid="capacity-estimate">
      <div className="text-sm font-medium">{t("estimateTitle")}</div>
      {estimate.status !== "estimated" ? (
        <p className="text-sm text-muted-foreground" data-testid="capacity-estimate-unavailable">
          {t("estimateUnavailable")}{why && ` ${why}`}
        </p>
      ) : (
        <>
          <RatesTable rows={[{
            label: t("rowEstimate"),
            cells: [rangeCell(estimate.rpm), rangeCell(estimate.input_tpm), rangeCell(estimate.output_tpm)],
          }]} />
          <p className="text-xs text-muted-foreground">
            {estimate.scope === "pd_pair" ? t("estimateBasisPair", basis) : t("estimateBasis", basis)}
          </p>
          {estimate.recipe_id && (
            <Link href={`/admin/recipes/${estimate.recipe_id}`} className={linkClass}>{t("viewRecipe")}</Link>
          )}
        </>
      )}
    </div>
  );
}

/** Whether the rates are the measured ones or scaled, from which counts, and what the scaling assumed. */
export function CapacityBasis({ scaling }: { scaling: CapacityScaling | null }) {
  const t = useTranslations("deploymentCapacity");
  if (!scaling) return <Badge>{t("badgeMeasured")}</Badge>;
  return (
    <>
      <p className="text-sm">
        <Badge variant="secondary" className="mr-2">{t("badgeScaled")}</Badge>
        {t(...countsMessage(scaling))}
      </p>
      {scalingNotes(scaling).map(([key, values]) => (
        <p key={key} className="text-sm text-muted-foreground" data-testid="capacity-scaling-note">{t(key, values)}</p>
      ))}
    </>
  );
}

function Measured({ capacity }: { capacity: DeploymentCapacity }) {
  const t = useTranslations("deploymentCapacity");
  const locale = useLocaleTag();
  const measurement = capacity.run_id && (
    <Link href={`/admin/benchmarks/${capacity.run_id}`} className={linkClass}>{t("viewMeasurement")}</Link>
  );
  const validation = <Link href="/admin/benchmarks/validations/new" className={linkClass}>{t("startValidation")}</Link>;

  if (capacity.rates && capacity.measured_rates) {
    const date = capacity.measured_at ? parseServerDate(capacity.measured_at).toLocaleDateString(locale) : "-";
    const { scaling, llmd_release: release } = capacity;
    return (
      <>
        <CapacityBasis scaling={scaling} />
        <p className="text-sm">{t(capacity.source === "recipe" ? "sourceRecipe" : "sourceDeployment", { date })}</p>
        {capacity.workload && (
          <BenchmarkWorkloadSummary run={{ kind: "performance", params: capacity.workload, result: null }} />
        )}
        {release && (
          <p className="text-sm text-muted-foreground" data-testid="capacity-release-note">
            {release.measured === release.current
              ? t("releaseTagsChanged", { release: release.current ?? "-" })
              : t("releaseChanged", { measured: release.measured ?? "-", current: release.current ?? "-" })}
          </p>
        )}
        <RatesTable rows={[
          { label: t("rowMeasured"), cells: rateCells(capacity.measured_rates) },
          ...(scaling ? [{ label: t("rowScaled"), cells: rateCells(capacity.rates) }] : []),
        ]} />
        <p className="text-xs text-muted-foreground">{t("inputWithCached")}</p>
        {measurement}
      </>
    );
  }
  if (capacity.status === "stale") {
    const reasons: Record<string, string> = {
      config_changed: t("reason_config_changed"), other_cluster: t("reason_other_cluster"),
      shared_router: t("reason_shared_router"), unconfirmed: t("reason_unconfirmed"),
      not_ready: t("reason_not_ready"), superseded: t("reason_superseded"),
      snapshot_changed: t("reason_snapshot_changed"),
    };
    return (
      <>
        <p className="text-sm font-medium text-amber-600 dark:text-amber-500">{t("staleTitle")}</p>
        {capacity.reason && reasons[capacity.reason] && (
          <p className="text-sm text-muted-foreground">{reasons[capacity.reason]}</p>
        )}
        <div className="flex gap-4">{measurement}{validation}</div>
      </>
    );
  }
  return (
    <>
      <p className="text-sm text-muted-foreground">{t("noneTitle")}</p>
      {validation}
    </>
  );
}

export function DeploymentCapacityCard({ deploymentId }: { deploymentId: string }) {
  const t = useTranslations("deploymentCapacity");
  const { data, error } = useDeploymentCapacity(deploymentId);
  const unmeasured = data?.status === "stale" || data?.status === "none";
  // The estimate is a side note: it loads on its own and never holds back the measured part.
  const estimate = useDeploymentCapacityEstimate(deploymentId, unmeasured);
  return (
    <Card className="gap-4 py-5" data-testid="deployment-capacity" data-status={data?.status}>
      <CardHeader><CardTitle className="text-base">{t("title")}</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        {error && !data && <p role="alert" className="text-sm text-destructive">{error.message}</p>}
        {data && <Measured capacity={data} />}
        {unmeasured && estimate.data && <Estimate estimate={estimate.data} />}
        {unmeasured && !estimate.data && estimate.error && (
          <p role="alert" className="border-t pt-4 text-sm text-muted-foreground">
            {t("estimateError", { message: estimate.error.message })}
          </p>
        )}
      </CardContent>
    </Card>
  );
}
