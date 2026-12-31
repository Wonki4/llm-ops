"use client";

import { Suspense } from "react";
import { Loader2 } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useTranslations } from "next-intl";

import { useMe, useModelSummary, useModels, type ModelSummary } from "@/hooks/use-api";
import { AccessGroupBadges } from "@/components/access-group-badges";
import { Badge } from "@/components/ui/badge";
import { usePageTab } from "@/components/page-tabs";
import { buildAccessGroupIndex } from "@/lib/access-groups";
import { elapsed, minute } from "@/lib/format";
import { useLocaleTag } from "@/lib/locale";
import { formatModelPrice } from "@/lib/model-pricing";
import { expandPersonalScope, grantState } from "@/lib/personal-access";
import { ModelLiveLatency } from "@/components/model-live-latency";
import { ModelIcon } from "@/components/model-icon";
import { WhoAnswers } from "@/components/model-input-rules";
import { ModalityValue } from "@/components/model-modality";
import { ModelStatusBadge } from "@/components/model-status-badge";
import { NumberStrip } from "@/components/number-strip";
import type { ModelStatus } from "@/types";
import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

function num(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

function fmt(v: unknown, digits = 2, suffix = ""): string {
  const n = num(v);
  return n === null ? "-" : `${n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}${suffix}`;
}

function get(obj: unknown, key: string): unknown {
  return obj && typeof obj === "object" ? (obj as Record<string, unknown>)[key] : undefined;
}

const clock = (hour: number) => `${String(hour).padStart(2, "0")}:00`;

function EmptyTab({ text }: { text: string }) {
  return <p className="py-8 text-center text-sm text-muted-foreground">{text}</p>;
}

function MeasuredAt({ tool, at }: { tool?: string; at?: string | null }) {
  const t = useTranslations("modelDetail");
  if (!at) return null;
  return (
    <p className="text-xs text-muted-foreground">
      {tool && `${tool} · `}{t("measuredAt", { time: minute(at) })}
    </p>
  );
}

function KVTable({ rows }: { rows: Array<[string, string]> }) {
  return (
    <Table>
      <TableBody>
        {rows.map(([k, v]) => (
          <TableRow key={k}>
            <TableCell className="w-1/2 text-muted-foreground">{k}</TableCell>
            <TableCell className="font-medium tabular-nums">{v}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function PerfDetailTab({ perf }: { perf: ModelSummary["performance"] }) {
  const t = useTranslations("modelDetail.performance");
  const localeTag = useLocaleTag();
  const raw = perf?.result ?? null;
  if (!raw) return <EmptyTab text={t("empty")} />;
  // Stored result wraps the runner output under `metrics`; `vllm bench serve`
  // emits a flat schema (throughput in req|tok/s, latencies in ms).
  const r =
    raw && typeof raw === "object" && "metrics" in (raw as Record<string, unknown>)
      ? (raw as Record<string, unknown>).metrics
      : raw;
  const duration = num(get(r, "duration"));
  const rows: Array<[string, string]> = [
    [t("outputThroughput"), fmt(get(r, "output_throughput"), 1, " tok/s")],
    [t("requestThroughput"), fmt(get(r, "request_throughput"), 2, " req/s")],
    [t("totalThroughput"), fmt(get(r, "total_token_throughput"), 1, " tok/s")],
    [t("completed"), fmt(get(r, "completed"), 0)],
    [t("outputTokens"), fmt(get(r, "total_output_tokens"), 0)],
    [t("duration"), duration === null ? "-" : elapsed(duration, localeTag)],
    [t("mean", { metric: "TTFT" }), fmt(get(r, "mean_ttft_ms"), 1, " ms")],
    ["TTFT P99", fmt(get(r, "p99_ttft_ms"), 1, " ms")],
    [t("mean", { metric: "TPOT" }), fmt(get(r, "mean_tpot_ms"), 2, " ms")],
    ["TPOT P99", fmt(get(r, "p99_tpot_ms"), 2, " ms")],
    [t("mean", { metric: "ITL" }), fmt(get(r, "mean_itl_ms"), 2, " ms")],
    [t("mean", { metric: "E2E" }), fmt(get(r, "mean_e2el_ms"), 1, " ms")],
  ];
  return (
    <div className="space-y-3">
      <MeasuredAt tool={perf?.tool} at={perf?.finished_at} />
      <KVTable rows={rows} />
    </div>
  );
}

function AccuracyDetailTab({ acc }: { acc: ModelSummary["accuracy"] }) {
  const t = useTranslations("modelDetail.performance");
  const r = acc?.result ?? null;
  const entries = r && typeof r === "object" ? Object.entries(r as Record<string, unknown>) : [];
  if (entries.length === 0) return <EmptyTab text={t("noAccuracy")} />;
  const rows: Array<[string, string]> = entries.map(([k, v]) => [
    k,
    num(v) !== null ? fmt(v, 4) : typeof v === "object" ? JSON.stringify(v) : String(v),
  ]);
  return (
    <div className="space-y-3">
      <MeasuredAt tool={acc?.tool} at={acc?.finished_at} />
      <KVTable rows={rows} />
    </div>
  );
}

function PricingDetailTab({ summary }: { summary: ModelSummary }) {
  const t = useTranslations("modelCostSchedule");
  const tp = useTranslations("modelDetail.prices");
  // days_of_week is 1=Mon..7=Sun (ISO); render localized short labels (월·화 / Mon·Tue).
  const dayNames = [t("mon"), t("tue"), t("wed"), t("thu"), t("fri"), t("sat"), t("sun")];
  return (
    <div className="space-y-4">
      <h3 className="text-sm font-medium">{t("defaultPricing")}</h3>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>{t("deployment")}</TableHead>
            <TableHead>{tp("input")}</TableHead><TableHead>{tp("output")}</TableHead><TableHead>{tp("cacheRead")}</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {summary.deployment_prices.map((price) => (
            <TableRow key={price.id}>
              <TableCell className="font-mono text-xs">{price.id}</TableCell>
              <TableCell>{formatModelPrice(price.input_cost_per_token)}</TableCell>
              <TableCell>{formatModelPrice(price.output_cost_per_token)}</TableCell>
              <TableCell>{formatModelPrice(price.cache_read_input_token_cost)}</TableCell>
            </TableRow>
          ))}
          {!summary.deployment_prices.length && (
            <TableRow><TableCell colSpan={4}>{t("noLivePrices")}</TableCell></TableRow>
          )}
        </TableBody>
      </Table>
      {summary.cost_schedule.length > 0 ? (
        <div className="space-y-1.5">
          <span className="text-xs font-medium text-muted-foreground">{tp("schedule", { timezone: summary.schedule_timezone })}</span>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{tp("hours")}</TableHead>
                <TableHead>{tp("days")}</TableHead>
                <TableHead>{tp("input")}</TableHead>
                <TableHead>{tp("output")}</TableHead>
                <TableHead>{tp("cacheRead")}</TableHead>
                <TableHead>{tp("priority")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {summary.cost_schedule.map((s, i) => (
                <TableRow key={i}>
                  <TableCell>
                    {clock(s.hour_start_local)}–{clock(s.hour_end_local)}
                  </TableCell>
                  <TableCell>
                    {[...s.days_of_week].sort((a, b) => a - b).map((d) => dayNames[d - 1] ?? d).join(", ")}
                  </TableCell>
                  <TableCell className="tabular-nums">{formatModelPrice(s.input_cost_per_token)}</TableCell>
                  <TableCell className="tabular-nums">{formatModelPrice(s.output_cost_per_token)}</TableCell>
                  <TableCell className="tabular-nums">{formatModelPrice(s.cache_read_cost_per_token)}</TableCell>
                  <TableCell className="tabular-nums">{s.priority}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">{tp("noSchedule")}</p>
      )}
    </div>
  );
}

function InfoDetailTab({ litellm }: { litellm: Record<string, unknown> | null }) {
  const t = useTranslations("modelDetail");
  const info = get(litellm, "model_info") ?? litellm;
  const groups = get(info, "access_groups");
  const known: Array<[string, unknown]> = [
    [t("info.provider"), get(get(litellm, "litellm_params"), "custom_llm_provider") || null],
    [t("info.mode"), get(info, "mode")],
    [t("info.maxInputTokens"), get(info, "max_input_tokens")],
    [t("info.maxOutputTokens"), get(info, "max_output_tokens")],
    [t("info.maxTokens"), get(info, "max_tokens")],
    [t("features.functionCallingSupport"), get(info, "supports_function_calling")],
    [t("features.visionSupport"), get(info, "supports_vision")],
    [t("info.parallelFunctionCalling"), get(info, "supports_parallel_function_calling")],
    [t("features.accessGroups"), Array.isArray(groups) && groups.length > 0 ? groups.join(", ") : null],
  ];
  const text = (v: unknown) => (typeof v === "number" ? v.toLocaleString("en-US") : typeof v === "boolean" ? (v ? "✓" : "✗") : String(v));
  const rows = known.filter(([, v]) => v !== undefined && v !== null).map(([k, v]): [string, string] => [k, text(v)]);
  if (rows.length === 0) return <EmptyTab text={t("info.empty")} />;
  return <KVTable rows={rows} />;
}

function ModelDetailPage() {
  const t = useTranslations("modelDetail");
  const tc = useTranslations("common");
  const back = <Link href="/models/dashboard">← {t("backToDashboard")}</Link>;
  const [tab,setTab]=usePageTab(["info","pricing","performance","accuracy"],"info");
  const params = useParams();
  const raw = params.modelName;
  const modelName = Array.isArray(raw) ? raw.join("/") : (raw ?? "");

  const { data: summary, isLoading, error } = useModelSummary(modelName || null);

  if (isLoading) {
    return (
      <div className="flex h-64 items-center justify-center">
        <Loader2 className="size-6 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (error || !summary) {
    return (
      <div className="space-y-4 p-6">
        <p className="text-sm text-muted-foreground">{t("loadError")}</p>
        <Button asChild variant="outline" size="sm">
          {back}
        </Button>
      </div>
    );
  }

  const provider = String(get(get(summary.litellm_info, "litellm_params"), "custom_llm_provider") ?? "");

  const info = get(summary.litellm_info, "model_info") ?? summary.litellm_info;
  const iconProvider = String(get(info, "litellm_provider") ?? provider);
  const deploymentPrices = summary.deployment_prices;
  function priceLabel(field: "input_cost_per_token" | "output_cost_per_token") {
    const prices = new Set(deploymentPrices.map((deployment) => deployment[field]));
    return prices.size > 1 ? t("prices.differs") : formatModelPrice([...prices][0]);
  }
  const ctx = num(get(info, "max_input_tokens")) ?? num(get(info, "max_tokens"));
  const maxOut = num(get(info, "max_output_tokens"));

  return (
    <div className="mx-auto min-w-0 max-w-5xl space-y-6 lg:p-6">
      <div className="space-y-2">
        <Button asChild variant="ghost" size="sm" className="-ml-2 h-7 text-muted-foreground">
          {back}
        </Button>
        <div className="flex items-center gap-3">
          <ModelIcon iconUrl={summary.catalog?.icon_url} provider={iconProvider} modelName={summary.model_name} size={32} />
          <h1 className="text-2xl font-bold">{summary.catalog?.display_name || summary.model_name}</h1>
          {summary.catalog?.status && <ModelStatusBadge status={summary.catalog.status as ModelStatus} />}
        </div>
        <p className="text-sm text-muted-foreground">
          {summary.model_name}
          {provider ? ` · ${provider}` : ""}
        </p>
        {summary.catalog?.description && (
          <p className="text-sm text-muted-foreground">{summary.catalog.description}</p>
        )}
        {Array.isArray(get(info, "access_groups")) && (get(info, "access_groups") as unknown[]).length > 0 && (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <span>{t("features.accessGroups")}</span>
            <AccessGroupBadges groups={(get(info, "access_groups") as unknown[]).map(String)} />
          </div>
        )}
        <PersonalUsableChip modelName={summary.model_name} />
        {summary.input_rule && <WhoAnswers rule={summary.input_rule} />}
      </div>

      <NumberStrip
        cells={[
          { label: t("summary.modality"), value: <ModalityValue info={info} /> },
          { label: t("prices.input"), value: priceLabel("input_cost_per_token") },
          { label: t("prices.output"), value: priceLabel("output_cost_per_token") },
          {
            label: t("summary.context"),
            value: ctx !== null ? tc("tokens", { tokens: ctx.toLocaleString("en-US") }) : "-",
            note: maxOut !== null && t("summary.maxOutput", { tokens: maxOut.toLocaleString("en-US") }),
          },
        ]}
      />

      <Tabs value={tab} onValueChange={setTab} className="w-full">
        <TabsList variant="line" className="w-full justify-start gap-3 overflow-x-auto rounded-none border-b sm:gap-6">
          <TabsTrigger value="info" className="flex-none px-1">{t("tabs.info")}</TabsTrigger>
          <TabsTrigger value="pricing" className="flex-none px-1">{t("tabs.pricing")}</TabsTrigger>
          <TabsTrigger value="performance" className="flex-none px-1">{t("tabs.performance")}</TabsTrigger>
          <TabsTrigger value="accuracy" className="flex-none px-1">{t("tabs.accuracy")}</TabsTrigger>
        </TabsList>
        <TabsContent value="performance" className="mt-4 space-y-4">
          {tab === "performance" && <ModelLiveLatency key={summary.model_name} modelName={summary.model_name} />}
          <Card>
            <CardContent className="space-y-4">
              <h3 className="text-base font-semibold">{t("latency.benchmark")}</h3>
              <PerfDetailTab perf={summary.performance} />
            </CardContent>
          </Card>
        </TabsContent>
        <TabsContent value="accuracy" className="mt-4">
          <Card>
            <CardContent className="pt-6">
              <AccuracyDetailTab acc={summary.accuracy} />
            </CardContent>
          </Card>
        </TabsContent>
        <TabsContent value="pricing" className="mt-4">
          <Card>
            <CardContent className="pt-6">
              <PricingDetailTab summary={summary} />
            </CardContent>
          </Card>
        </TabsContent>
        <TabsContent value="info" className="mt-4">
          <Card>
            <CardContent className="pt-6">
              <InfoDetailTab litellm={summary.litellm_info} />
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  );
}


/** "Usable with my personal key" — shown only to users who hold a personal grant covering this model. */
function PersonalUsableChip({ modelName }: { modelName: string }) {
  const t = useTranslations("modelDetail");
  const { data: me } = useMe();
  const state = grantState(me?.models);
  const direct = state === "all" || (state === "custom" && me?.models?.includes(modelName));
  const needsGroups = state === "custom" && !direct;
  const { data: models } = useModels(needsGroups);
  const usable = direct || (needsGroups && models && expandPersonalScope(
    me?.models, buildAccessGroupIndex(models), new Map(models.map((m) => [m.model_name, m])), models,
  ).some((g) => g.name === modelName));
  if (!usable) return null;
  return (
    <div>
      <Badge variant="outline" data-testid="personal-usable">{t("personalUsable")}</Badge>
    </div>
  );
}

export default function Page(){return <Suspense><ModelDetailPage /></Suspense>;}
