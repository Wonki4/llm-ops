import type { PrometheusSettingsBody, PrometheusTestResult } from "@/hooks/use-api";
import type { K8sClusterSummary } from "@/types";

export interface PrometheusForm {
  url: string;
  shared: boolean;
  label: string;
  value: string;
  namespaceLabel: string;
  podLabel: string;
  token: string;
  removeToken: boolean;
}

export function prometheusForm(cluster?: K8sClusterSummary | null): PrometheusForm {
  return {
    url: cluster?.prometheus_url ?? "",
    shared: cluster?.prometheus_shared ?? false,
    label: cluster?.prometheus_cluster_label ?? "",
    value: cluster?.prometheus_cluster_value ?? "",
    namespaceLabel: cluster?.prometheus_namespace_label ?? "",
    podLabel: cluster?.prometheus_pod_label ?? "",
    token: "",
    removeToken: false,
  };
}

export function prometheusBody(form: PrometheusForm): PrometheusSettingsBody {
  const url = form.url.trim();
  return {
    prometheus_url: url || null,
    prometheus_shared: Boolean(url) && form.shared,
    prometheus_cluster_label: (url && form.label.trim()) || null,
    prometheus_cluster_value: (url && form.value.trim()) || null,
    prometheus_namespace_label: (url && form.namespaceLabel.trim()) || null,
    prometheus_pod_label: (url && form.podLabel.trim()) || null,
    ...(url && form.removeToken ? { prometheus_bearer_token: null } : {}),
    ...(url && !form.removeToken && form.token.trim()
      ? { prometheus_bearer_token: form.token.trim() }
      : {}),
  };
}

export function withLabelNames(form: PrometheusForm, names: NonNullable<PrometheusTestResult["suggestion"]>): PrometheusForm {
  return { ...form, namespaceLabel: names.namespace, podLabel: names.pod };
}

/** The labels to choose the names from: where none is known to tell the pod, a person may know it among all of them. */
export function shownLabels({ state, labels }: Pick<PrometheusTestResult, "state" | "labels">) {
  if (state === "no_pod_label") return labels;
  return state === "other_labels" || state === "better_labels" ? labels.filter((label) => label.use) : [];
}

export function changedPrometheusSettings(form: PrometheusForm, cluster?: K8sClusterSummary | null): PrometheusSettingsBody {
  const original = prometheusBody(prometheusForm(cluster));
  const fields = prometheusBody(form);
  const keys = Object.keys(fields) as (keyof PrometheusSettingsBody)[];
  return Object.fromEntries(keys.filter((key) => fields[key] !== original[key]).map((key) => [key, fields[key]]));
}
