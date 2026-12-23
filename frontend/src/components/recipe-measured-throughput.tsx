"use client";

import Link from "next/link";
import { useFormatter, useTranslations } from "next-intl";

import { BenchmarkWorkloadSummary } from "@/components/benchmark-workload-summary";
import { useClusterName } from "@/components/serving-scope-filter";
import { Badge } from "@/components/ui/badge";
import { useRecipeMeasuredThroughput } from "@/hooks/use-api";
import { parseServerDate, useLocaleTag } from "@/lib/locale";
import type { CapacityRates, RecipeMeasurement, ServingRecipe } from "@/types";

const LINK = "text-sm text-primary underline-offset-4 hover:underline";
const OBJECTIVES = ["ttft_ms", "tpot_ms", "e2el_ms", "min_slo_percent"] as const;

function Measurement({ entry, defaultRelease }: { entry: RecipeMeasurement; defaultRelease: string | null }) {
  const t = useTranslations("recipeMeasured");
  const format = useFormatter();
  const locale = useLocaleTag();
  const clusterName = useClusterName();
  const gpu = (pool: RecipeMeasurement["pools"][number]) => pool.gpu_type
    ? t("gpu", { gpu: pool.gpu_type, count: pool.gpu_count }) : t("gpuUnnamed", { count: pool.gpu_count });
  const hardware = entry.pools.flatMap(pool => pool.role === "aggregated"
    ? [gpu(pool), t("oneReplica")] : [t(pool.role, { replicas: pool.replicas, gpu: gpu(pool) })]);
  if (entry.pools.length > 1) hardware.push(t("wholePd"));
  const { llmd_release: release, scaling } = entry;
  const rate = (key: keyof CapacityRates, rates: CapacityRates) =>
    format.number(rates[key], { maximumFractionDigits: key === "rpm" ? 1 : 0 });
  const cautions = [
    scaling?.limiting && t("ratioChanged", {
      pool: scaling.limiting === "prefill" ? "Prefill" : "Decode",
      factor: format.number(scaling.factor, { maximumFractionDigits: 2 }),
    }),
    scaling && scaling.discount_percent > 0 && t("discounted", { percent: scaling.discount_percent }),
    entry.pools.some(pool => pool.gpu_differs) && t("gpuDiffers"),
    release && !release.is_default && defaultRelease && t("releaseDiffers", { current: defaultRelease }),
    entry.may_be_higher && t("mayBeHigher"),
  ].filter(Boolean);

  return <li className="space-y-3 border-t pt-4 first:border-t-0 first:pt-0">
    {scaling && <p className="flex flex-wrap items-center gap-2 text-sm">
      <Badge variant="outline">{t("scaled")}</Badge>
      {t("scaledCounts", {
        fromPrefill: scaling.measured.prefill, fromDecode: scaling.measured.decode,
        toPrefill: scaling.current.prefill, toDecode: scaling.current.decode,
      })}
    </p>}
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
      <BenchmarkWorkloadSummary run={{ kind: "performance", params: entry.workload, result: null }} />
      {entry.workload.scenario_id && <span className="text-xs text-muted-foreground">
        {t("scenario", { id: entry.workload.scenario_id })}</span>}
      {entry.workload.ignore_eos && <span className="text-xs text-muted-foreground">{t("fullOutput")}</span>}
    </div>
    <dl className="grid gap-2 sm:grid-cols-3">
      {(["rpm", "input_tpm", "output_tpm"] as const).map(key => <div className="rounded-md bg-muted/50 px-3 py-2" key={key}>
        <dt className="text-xs text-muted-foreground">{t(key)}</dt>
        <dd data-testid={`measured-${key}`} className="mt-1 text-xl font-semibold tabular-nums">
          {rate(key, entry.rates)}</dd>
        {scaling && <dd className="text-xs tabular-nums text-muted-foreground">
          {t("measuredRate", { value: rate(key, scaling.measured_rates) })}</dd>}
      </div>)}
    </dl>
    <div className="space-y-1 text-sm text-muted-foreground">
      <p>{t("objectives")} · {OBJECTIVES.filter(key => entry.slo[key] != null)
        .map(key => t(`slo_${key}`, { value: entry.slo[key]! })).join(" · ")}</p>
      <p>{[
        t("measuredAt", { date: parseServerDate(entry.measured_at).toLocaleDateString(locale) }),
        ...hardware,
        clusterName(entry.cluster_id),
        release ? t("release", { name: release.name }) : t("releaseUnknown"),
      ].join(" · ")}</p>
    </div>
    {cautions.length > 0 && <ul className="space-y-1 text-sm text-amber-700 dark:text-amber-400">
      {cautions.map((caution, index) => <li key={index}>{caution}</li>)}
    </ul>}
    <Link href={`/admin/benchmarks/${entry.run_id}`} className={LINK}>{t("viewMeasurement")}</Link>
  </li>;
}

/** Throughput that validations measured with the saved settings, apart from anything estimated. */
export function RecipeMeasuredThroughput({ recipe }: { recipe: ServingRecipe }) {
  const t = useTranslations("recipeMeasured");
  const { data, error, isPending } = useRecipeMeasuredThroughput(recipe);
  const unsearched = data?.passed_without_search;
  return <section aria-label={t("title")} data-testid="recipe-measured-throughput"
    className="space-y-4 rounded-lg border bg-card p-4">
    <div>
      <h2 className="font-semibold">{t("title")}</h2>
      <p className="mt-1 text-sm text-muted-foreground">{t(recipe.serving_mode === "pd" ? "descriptionPd" : "description")}</p>
    </div>
    {isPending && <div aria-busy="true" className="h-20 animate-pulse rounded-md bg-muted" />}
    {error && <p role="alert" className="text-sm text-destructive">{error.message}</p>}
    {data && (data.measurements.length > 0 ? <>
      <ul className="space-y-4">{data.measurements.map(entry =>
        <Measurement key={entry.run_id} entry={entry} defaultRelease={data.default_release} />)}</ul>
      <p className="text-xs text-muted-foreground">{t("note")}</p>
    </> : <div className="space-y-2">
      <p className="text-sm">{t(unsearched ? "withoutSearch" : "none")}</p>
      <div className="flex flex-wrap gap-4">
        <Link href={`/admin/benchmarks/validations/new?recipes=${recipe.id}`} className={LINK}>{t("startValidation")}</Link>
        {unsearched && <Link href={`/admin/benchmarks/validations/${unsearched.id}`} className={LINK}>
          {t("viewValidation")}</Link>}
      </div>
    </div>)}
  </section>;
}
