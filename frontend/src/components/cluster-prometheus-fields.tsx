"use client";

import { Loader2, Plug } from "lucide-react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useTestClusterPrometheus, type PrometheusTestResult } from "@/hooks/use-api";
import { prometheusBody, shownLabels, withLabelNames, type PrometheusForm } from "@/lib/cluster-prometheus";
import type { K8sClusterSummary } from "@/types";

interface Props {
  form: PrometheusForm;
  cluster: K8sClusterSummary | null;
  onChange: (form: PrometheusForm) => void;
}

const YELLOW = "border-amber-500/40 bg-amber-500/10";
const LOOK: Record<PrometheusTestResult["state"], string> = {
  found: "border-emerald-600/30 bg-emerald-600/5", unreachable: "border-destructive/40 bg-destructive/10",
  better_labels: YELLOW, other_labels: YELLOW, no_pod_label: YELLOW, renamed: YELLOW, none: YELLOW,
};

function TestResult({ result, scoped, onFill }: {
  result: PrometheusTestResult; scoped: boolean; onFill: (names: NonNullable<PrometheusTestResult["suggestion"]>) => void;
}) {
  const t = useTranslations("settings.clusters.prometheus");
  const { state, suggestion } = result;
  const labels = shownLabels(result);
  const told = state === "none" && scoped ? "none_in_cluster"
    : state === "better_labels" && suggestion?.pods === result.pods ? "passed_on" : state;
  return (
    <div role="status" className={`space-y-3 rounded-md border p-3 text-sm ${LOOK[state]}`}>
      <p>{t(`result.${told}`, { pods: result.pods, better: suggestion?.pods ?? 0 })}</p>
      {labels.length > 0 && (
        <Table className="text-xs [&_th]:whitespace-normal">
          <TableHeader>
            <TableRow>
              <TableHead>{t("foundLabel")}</TableHead>
              <TableHead>{t("foundExample")}</TableHead>
              <TableHead>{t("foundUse")}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {labels.map(({ name, example, use }) => (
              <TableRow key={name}>
                <TableCell className="font-mono whitespace-normal break-all">{name}</TableCell>
                <TableCell className="font-mono whitespace-normal break-all">{example}</TableCell>
                <TableCell>{use ? t(`use.${use}`) : "-"}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
      {suggestion && (
        <Button type="button" variant="outline" size="sm" onClick={() => onFill(suggestion)}>{t("fillNames")}</Button>
      )}
    </div>
  );
}

export function ClusterPrometheusFields({ form, cluster, onChange }: Props) {
  const t = useTranslations("settings.clusters.prometheus");
  const test = useTestClusterPrometheus();
  const changingTokenDestination = cluster?.prometheus_has_token && form.url.trim().replace(/\/+$/, "") !== cluster.prometheus_url;
  function update(patch: Partial<PrometheusForm>) {
    test.reset();
    onChange({ ...form, ...patch });
  }
  const run = (tested: PrometheusForm) => test.mutate({ ...prometheusBody(tested), cluster_id: cluster?.id });
  return (
    <fieldset className="min-w-0 space-y-3 rounded-lg border p-3">
      <legend className="px-1 text-sm font-semibold">{t("title")}</legend>
      <div className="space-y-1">
        <Label htmlFor="prometheus-url">{t("url")}</Label>
        <Input id="prometheus-url" type="url" value={form.url} placeholder="https://prometheus.example.com"
          onChange={(e) => update({ url: e.target.value })} />
        <p className="text-xs text-muted-foreground">{t("urlHint")}</p>
      </div>
      {form.url.trim() && (
        <>
          <div className="space-y-1">
            <Label htmlFor="prometheus-scope">{t("scope")}</Label>
            <FormSelect id="prometheus-scope" className="w-full" value={form.shared ? "shared" : "dedicated"}
              onValueChange={(value) => update({ shared: value === "shared" })}>
              <FormSelectItem value="dedicated">{t("dedicated")}</FormSelectItem>
              <FormSelectItem value="shared">{t("central")}</FormSelectItem>
            </FormSelect>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1">
              <Label htmlFor="prometheus-label">{t("label")}</Label>
              <Input id="prometheus-label" value={form.label} required={form.shared} placeholder="cluster"
                onChange={(e) => update({ label: e.target.value })} />
            </div>
            <div className="space-y-1">
              <Label htmlFor="prometheus-value">{t("value")}</Label>
              <Input id="prometheus-value" value={form.value} required={form.shared} placeholder="gpu-a"
                onChange={(e) => update({ value: e.target.value })} />
            </div>
          </div>
          <p className="text-xs text-muted-foreground">{form.shared ? t("sharedHint") : t("dedicatedHint")}</p>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1">
              <Label htmlFor="prometheus-namespace-label">{t("namespaceLabel")}</Label>
              <Input id="prometheus-namespace-label" value={form.namespaceLabel} placeholder="namespace"
                onChange={(e) => update({ namespaceLabel: e.target.value })} />
            </div>
            <div className="space-y-1">
              <Label htmlFor="prometheus-pod-label">{t("podLabel")}</Label>
              <Input id="prometheus-pod-label" value={form.podLabel} placeholder="pod"
                onChange={(e) => update({ podLabel: e.target.value })} />
            </div>
          </div>
          <p className="text-xs text-muted-foreground">{t("labelNamesHint")}</p>
          <div className="space-y-1">
            <Label htmlFor="prometheus-token">{t("token")}</Label>
            <Input id="prometheus-token" type="password" autoComplete="new-password" value={form.token}
              disabled={form.removeToken} placeholder={cluster?.prometheus_has_token && !changingTokenDestination ? t("tokenSaved") : undefined}
              onChange={(e) => update({ token: e.target.value })} />
            {changingTokenDestination && <p className="text-xs text-muted-foreground">{t("tokenDestination")}</p>}
            {cluster?.prometheus_has_token && (
              <label className="flex items-center gap-2 text-xs">
                <input type="checkbox" checked={form.removeToken}
                  onChange={(e) => update({ removeToken: e.target.checked, token: "" })} />
                {t("removeToken")}
              </label>
            )}
          </div>
          <Button type="button" variant="outline" size="sm" disabled={test.isPending} onClick={() => run(form)}>
            {test.isPending ? <Loader2 className="size-4 animate-spin" /> : <Plug className="size-4" />}
            {t("test")}
          </Button>
          {test.error && <p role="status" className="text-xs text-destructive">{test.error.message}</p>}
          {test.data && (
            <TestResult result={test.data} scoped={Boolean(form.label.trim())} onFill={(names) => {
              const filled = withLabelNames(form, names);
              onChange(filled);
              run(filled);
            }} />
          )}
        </>
      )}
    </fieldset>
  );
}
