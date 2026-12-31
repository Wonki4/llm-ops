"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";

import type {
  GpuTypeOption, KvEventsOptions, PoolConfig, ProbeDefaults, ProbeSpec, ProbesSpec, RolloutMode, RuntimeOptions, ServingEngine,
} from "@/types";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { StorageMountsEditor } from "@/components/storage-mounts-editor";
import { Area, EngineArgsFields, Field, invalidProps, ROW_GRID, withEngineArg, type FieldErrors } from "@/components/engine-args-fields";
import { CollapsibleSection, FormSection } from "@/components/form-section";
import { linesToList, linesToMap, linesToTolerations, listToLines, mapToLines, tolerationsToLines } from "@/lib/placement";
import { accessLogExcludePaths } from "@/lib/serving-engines";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";

type OptionalText =
  | "cpu_request" | "cpu_limit" | "memory_request" | "memory_limit";
type OptionalProbe = "liveness" | "startup";

/**
 * The sections that describe one serving pool (rendered inside a FormCard):
 * image & model, resources, storage, engine args, then folded health checks,
 * env, runtime and placement with a one-line summary each.
 * An aggregated recipe binds these to the recipe row; a P/D recipe renders
 * one set per pool. Line-oriented text areas keep their own string state
 * and emit the parsed value on every change.
 */
export function PoolConfigCards({
  idPrefix, engine, value, onChange, gpuTypes, pdHints, errors,
}: {
  idPrefix: string;
  engine: ServingEngine;
  value: PoolConfig;
  onChange: (patch: Partial<PoolConfig>) => void;
  gpuTypes: GpuTypeOption[];
  /** P/D: show the startup-probe default note. */
  pdHints?: boolean;
  errors?: FieldErrors;
}) {
  const t = useTranslations("servingRecipes");
  const id = (s: string) => `${idPrefix}-${s}`;
  const [argsText, setArgsText] = useState(() => listToLines(value.vllm_extra_args));
  const [accessLogPathsText, setAccessLogPathsText] = useState(() => listToLines(accessLogExcludePaths(value.runtime)));
  const [envText, setEnvText] = useState(() => mapToLines(value.env));
  const [nsText, setNsText] = useState(() => mapToLines(value.node_selector));
  const [tolText, setTolText] = useState(() => tolerationsToLines(value.tolerations));
  const [extraResText, setExtraResText] = useState(() => mapToLines(value.runtime?.extra_resources ?? null));
  const [extraPortsText, setExtraPortsText] = useState(() =>
    Object.entries(value.runtime?.extra_ports ?? {}).map(([k, v]) => `${k}=${v}`).join("\n"),
  );
  const runtime: RuntimeOptions = value.runtime ?? {};

  const text = (k: "image" | "model_path" | "gpu_resource_key") => (e: React.ChangeEvent<HTMLInputElement>) =>
    onChange({ [k]: e.target.value });
  const optText = (k: OptionalText) => (e: React.ChangeEvent<HTMLInputElement>) => onChange({ [k]: e.target.value || null });

  function setProbe(kind: "readiness" | OptionalProbe, key: keyof ProbeSpec, raw: string) {
    const probes: ProbesSpec = { ...(value.probes ?? {}) };
    const spec: ProbeSpec = { ...(probes[kind] ?? {}) };
    if (raw === "") delete spec[key];
    else if (key === "path") spec.path = raw;
    else spec[key] = Number(raw);
    probes[kind] = spec;
    onChange({ probes });
  }
  function setOptionalProbe(kind: OptionalProbe, enabled: boolean) {
    onChange({ probes: { ...(value.probes ?? {}), [kind]: enabled ? (value.probes?.[kind] ?? {}) : null } });
  }
  function setRuntime(patch: Partial<RuntimeOptions>) {
    const next: RuntimeOptions = { ...runtime, ...patch };
    const empty = !next.shm_size_gi && !next.host_ipc && !next.privileged
      && !Object.keys(next.extra_resources ?? {}).length && !Object.keys(next.extra_ports ?? {}).length
      && !next.rollout && next.termination_grace_seconds == null && next.prestop_sleep_seconds == null
      && !next.kv_events && next.access_log_exclude_paths == null;
    onChange({ runtime: empty ? null : next });
  }
  const seconds = (k: "termination_grace_seconds" | "prestop_sleep_seconds") => (e: React.ChangeEvent<HTMLInputElement>) =>
    setRuntime({ [k]: e.target.value === "" ? null : Number(e.target.value) });
  const kv = runtime.kv_events ?? null;
  function setKv(patch: Partial<KvEventsOptions>) {
    setRuntime({ kv_events: { ...(kv ?? {}), ...patch } });
  }
  const kvNumber = (k: "buffer_steps" | "hwm" | "max_queue_size") => (e: React.ChangeEvent<HTMLInputElement>) =>
    setKv({ [k]: e.target.value === "" ? null : Number(e.target.value) });

  const probes = value.probes ?? {};
  const probeSummary = [
    `readiness ${probes.readiness?.port ? `:${probes.readiness.port}` : ""}${probes.readiness?.path ?? READINESS_DEFAULTS.path} · ${probes.readiness?.initial_delay_seconds ?? READINESS_DEFAULTS.initial_delay_seconds}s`,
    probes.liveness != null && "liveness",
    probes.startup != null && "startup",
  ].filter(Boolean).join(" · ");
  const envCount = Object.keys(value.env ?? {}).length;
  const runtimeSummary = [
    runtime.host_ipc && "hostIPC",
    runtime.privileged && "privileged",
    ...Object.entries(runtime.extra_resources ?? {}).map(([k, v]) => `${k}=${v}`),
    ...Object.entries(runtime.extra_ports ?? {}).map(([k, v]) => `${k}:${v}`),
    runtime.rollout === "replace" && "rollout=replace",
    runtime.termination_grace_seconds != null && `grace=${runtime.termination_grace_seconds}s`,
    runtime.prestop_sleep_seconds != null && `preStop=${runtime.prestop_sleep_seconds}s`,
  ].filter(Boolean).join(" · ");
  const kvSummary = kv
    ? [kv.endpoint || KV_EVENTS_DEFAULTS.endpoint, kv.replay_endpoint && `replay ${kv.replay_endpoint}`]
      .filter(Boolean).join(" · ")
    : t("kvEventsOff");
  const placementSummary = [
    value.gpu_resource_key !== "nvidia.com/gpu" && value.gpu_resource_key,
    ...Object.entries(value.node_selector ?? {}).map(([k, v]) => `${k}=${v}`),
    (value.tolerations?.length ?? 0) > 0 && `tolerations ${value.tolerations!.length}`,
  ].filter(Boolean).join(" · ");
  const inline = "text-xs text-muted-foreground";

  return (
    <>
      <FormSection title={t("sectionImage")}>
        <Field id={id("image")} label={t("image")} error={errors?.[id("image")]} required>
          <Input id={id("image")} {...invalidProps(id("image"), errors?.[id("image")])} className="font-mono" value={value.image} onChange={text("image")} />
        </Field>
        <Field id={id("model-path")} label={t("modelPath")} error={errors?.[id("model-path")]} required>
          <Input id={id("model-path")} {...invalidProps(id("model-path"), errors?.[id("model-path")])} className="font-mono" value={value.model_path} onChange={text("model_path")} />
        </Field>
      </FormSection>

      <FormSection title={t("sectionResources")}>
        <Field id={id("gpu-count")} label={t("resGpu")} hint={t("gpuTypeHint")}>
          <div className="flex items-center gap-2">
            <Input
              id={id("gpu-count")} aria-label={t("gpuCount")} type="number" min={0} className="w-20 shrink-0" value={value.gpu_count}
              onChange={(e) => onChange({ gpu_count: e.target.value === "" ? 0 : Number(e.target.value) })}
            />
            <span className={inline}>×</span>
            <FormSelect placeholder={t("gpuTypeNone")}
              id={id("gpu-type")}
              aria-label={t("gpuType")}
              className="flex-1 font-mono"
              value={value.gpu_type ?? ""}
              onValueChange={(selectedValue) => onChange({ gpu_type: selectedValue || null })}
            >
              <FormSelectItem value="">{t("gpuTypeNone")}</FormSelectItem>
              {gpuTypes.map((g) => <FormSelectItem key={g.name} value={g.name}>{g.name}</FormSelectItem>)}
              {/* A saved value no cluster defines any more stays selectable instead of silently clearing. */}
              {value.gpu_type && !gpuTypes.some((g) => g.name === value.gpu_type) && (
                <FormSelectItem value={value.gpu_type}>{t("gpuTypeUnregistered", { name: value.gpu_type })}</FormSelectItem>
              )}
            </FormSelect>
          </div>
        </Field>
        <Field id={id("cpu-req")} label={t("resCpu")}>
          <div className="grid grid-cols-[auto_minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-2">
            <span className={inline}>{t("resRequest")}</span>
            <Input id={id("cpu-req")} aria-label={t("cpuRequest")} placeholder="4" value={value.cpu_request ?? ""} onChange={optText("cpu_request")} />
            <span className={inline}>{t("resLimit")}</span>
            <Input id={id("cpu-limit")} aria-label={t("cpuLimit")} placeholder="8" value={value.cpu_limit ?? ""} onChange={optText("cpu_limit")} />
          </div>
        </Field>
        <Field id={id("mem-req")} label={t("resMemory")}>
          <div className="grid grid-cols-[auto_minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-2">
            <span className={inline}>{t("resRequest")}</span>
            <Input id={id("mem-req")} aria-label={t("memoryRequest")} placeholder="32Gi" value={value.memory_request ?? ""} onChange={optText("memory_request")} />
            <span className={inline}>{t("resLimit")}</span>
            <Input id={id("mem-limit")} aria-label={t("memoryLimit")} placeholder="64Gi" value={value.memory_limit ?? ""} onChange={optText("memory_limit")} />
          </div>
        </Field>
        <Field id={id("shm")} label={t("resShm")} hint={t("shmHint")}>
          <div className="flex items-center gap-2">
            <Input
              id={id("shm")} type="number" min={1} max={4096} step={1} className="w-28"
              value={runtime.shm_size_gi ?? ""}
              onChange={(e) => setRuntime({ shm_size_gi: e.target.value === "" ? null : Number(e.target.value) })}
            />
            <span className={inline}>Gi · /dev/shm</span>
          </div>
          {(value.gpu_count ?? 0) >= 2 && !runtime.shm_size_gi && (
            <p className="text-xs text-amber-700 dark:text-amber-400" data-testid={id("shm-warning")}>{t("shmMultiGpuWarning")}</p>
          )}
        </Field>
      </FormSection>

      <FormSection title={t("sectionStorage")}>
        <StorageMountsEditor
          idPrefix={idPrefix}
          value={value.storages ?? []}
          onChange={(storages) => onChange({ storages })}
          modelPath={value.model_path}
        />
      </FormSection>

      <FormSection title={t("sectionEngineArgs")} hint={t("engineArgsHint")}>
        <EngineArgsFields
          engine={engine} values={value.engine_args} extraArgs={value.vllm_extra_args} idPrefix={id("arg")} errors={errors}
          onChange={(key, v) => onChange({ engine_args: withEngineArg(value.engine_args, key, v) })}
        />
        <Field id={id("args")} label={t("extraArgs")} hint={pdHints ? t("pdHint") : t("extraArgsPortHint")}>
          <Area
            id={id("args")} value={argsText}
            placeholder={engine === "sglang" ? "--log-level=info\n--schedule-policy=lpm" : "--max-model-len=8192\n--tensor-parallel-size=2"}
            onChange={(v) => { setArgsText(v); onChange({ vllm_extra_args: linesToList(v) }); }}
          />
        </Field>
        <Field id={id("access-log-paths")} label={t("accessLogExcludePaths")} hint={t("accessLogExcludePathsHint")}>
          <Area
            id={id("access-log-paths")} rows={3} value={accessLogPathsText}
            onChange={(v) => {
              setAccessLogPathsText(v);
              setRuntime({ access_log_exclude_paths: linesToList(v) ?? [] });
            }}
          />
        </Field>
      </FormSection>

      {/* vLLM only; a value left over from a switch to another engine stays visible so it can be turned off. */}
      {(engine === "vllm" || kv != null) && (
        <CollapsibleSection title={t("sectionKvEvents")} summary={kvSummary} hint={t("kvEventsHint")}>
          <label className="flex items-center gap-2 text-xs font-medium">
            <input
              type="checkbox" data-testid={id("kv-enable")} checked={kv != null}
              onChange={(e) => setRuntime({ kv_events: e.target.checked ? { ...KV_EVENTS_DEFAULTS } : null })}
            />
            {t("kvEventsEnable")}
          </label>
          {engine !== "vllm" && <p className="text-xs text-amber-700 dark:text-amber-400">{t("kvEventsVllmOnly")}</p>}
          {kv != null && (
            <>
              <Field id={id("kv-endpoint")} label={t("kvEventsEndpoint")} hint={t("kvEventsEndpointHint")}>
                <Input
                  id={id("kv-endpoint")} className="font-mono" placeholder={KV_EVENTS_DEFAULTS.endpoint}
                  value={kv.endpoint ?? ""} onChange={(e) => setKv({ endpoint: e.target.value })}
                />
              </Field>
              <Field id={id("kv-replay")} label={t("kvEventsReplay")} hint={t("kvEventsReplayHint")}>
                <Input
                  id={id("kv-replay")} className="font-mono" placeholder={KV_EVENTS_DEFAULTS.replay_endpoint}
                  value={kv.replay_endpoint ?? ""} onChange={(e) => setKv({ replay_endpoint: e.target.value || null })}
                />
              </Field>
              <Field id={id("kv-topic")} label={t("kvEventsTopic")} hint={t("kvEventsTopicHint")}>
                <Input
                  id={id("kv-topic")} className="font-mono" placeholder="kv@$(POD_IP):<port>@<served-model-name>"
                  value={kv.topic ?? ""} onChange={(e) => setKv({ topic: e.target.value || null })}
                />
              </Field>
              <Field id={id("kv-buffer-steps")} label={t("kvEventsQueues")} hint={t("kvEventsQueuesHint")}>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                  {KV_QUEUE_FIELDS.map(({ key, min, placeholder }) => (
                    <label key={key} className="min-w-0 space-y-1">
                      <span className={`${inline} font-mono`}>{key}</span>
                      <Input
                        id={id(`kv-${key.replaceAll("_", "-")}`)} type="number" min={min} step={1} placeholder={placeholder}
                        value={kv[key] ?? ""} onChange={kvNumber(key)}
                      />
                    </label>
                  ))}
                </div>
              </Field>
            </>
          )}
        </CollapsibleSection>
      )}

      <CollapsibleSection title={t("sectionProbes")} summary={probeSummary} hint={t("probesHint")}>
        <ProbeFields
          idPrefix={idPrefix} kind="readiness" title={t("readiness")}
          spec={probes.readiness ?? null} defaults={READINESS_DEFAULTS}
          onChange={(k, v) => setProbe("readiness", k, v)}
        />
        <label className="flex items-center gap-2 text-xs font-medium">
          <input type="checkbox" checked={probes.liveness != null} onChange={(e) => setOptionalProbe("liveness", e.target.checked)} />
          {t("livenessEnable")}
        </label>
        {probes.liveness != null && (
          <ProbeFields
            idPrefix={idPrefix} kind="liveness" title={t("liveness")}
            spec={probes.liveness} defaults={LIVENESS_DEFAULTS}
            onChange={(k, v) => setProbe("liveness", k, v)}
          />
        )}
        <label className="flex items-center gap-2 text-xs font-medium">
          <input type="checkbox" checked={probes.startup != null} onChange={(e) => setOptionalProbe("startup", e.target.checked)} />
          {t("startupEnable")}
        </label>
        {pdHints && <p className="text-xs text-muted-foreground">{t("startupPdHint")}</p>}
        {probes.startup != null && (
          <ProbeFields
            idPrefix={idPrefix} kind="startup" title={t("startup")}
            spec={probes.startup} defaults={STARTUP_DEFAULTS}
            onChange={(k, v) => setProbe("startup", k, v)}
          />
        )}
      </CollapsibleSection>

      <CollapsibleSection title={t("env")} summary={envCount ? t("summaryCount", { count: envCount }) : t("summaryNone")} hint={t("envHint")}>
        <Area
          id={id("env")} aria-label={t("env")} value={envText} placeholder={"HF_HOME=/models/.cache\nVLLM_LOGGING_LEVEL=INFO"}
          onChange={(v) => { setEnvText(v); onChange({ env: linesToMap(v) }); }}
        />
      </CollapsibleSection>

      <CollapsibleSection title={t("sectionRuntime")} summary={runtimeSummary || t("summaryDefault")} hint={t("runtimeHint")}>
        <div className="flex flex-wrap gap-x-5 gap-y-1.5 sm:pl-[9.5rem]">
          <label className="flex items-center gap-1.5 text-xs">
            <input type="checkbox" checked={!!runtime.host_ipc} onChange={(e) => setRuntime({ host_ipc: e.target.checked })} />
            {t("runtimeHostIpc")}
          </label>
          <label className="flex items-center gap-1.5 text-xs">
            <input type="checkbox" checked={!!runtime.privileged} onChange={(e) => setRuntime({ privileged: e.target.checked })} />
            {t("runtimePrivileged")}
          </label>
        </div>
        <Field id={id("extra-resources")} label={t("runtimeExtraResources")} hint={t("runtimeExtraResourcesHint")}>
          <Area
            id={id("extra-resources")} rows={2} value={extraResText} placeholder="rdma/rdma_shared_device_a=1"
            onChange={(v) => { setExtraResText(v); setRuntime({ extra_resources: linesToMap(v) ?? {} }); }}
          />
        </Field>
        <Field id={id("extra-ports")} label={t("runtimeExtraPorts")} hint={t("runtimeExtraPortsHint")}>
          <Area
            id={id("extra-ports")} rows={2} value={extraPortsText} placeholder={"metrics=9100\nkv-events=5556"}
            onChange={(v) => {
              setExtraPortsText(v);
              const ports = Object.entries(linesToMap(v) ?? {}).map(([k, p]) => [k, Number(p)] as const);
              setRuntime({ extra_ports: Object.fromEntries(ports) });
            }}
          />
        </Field>
        <Field id={id("rollout")} label={t("runtimeRollout")} hint={t("runtimeRolloutHint")}>
          <FormSelect
            id={id("rollout")}
            className="w-full"
            value={runtime.rollout ?? ROLLOUT_DEFAULTS.rollout}
            onValueChange={(selectedValue) => setRuntime({ rollout: selectedValue === "replace" ? "replace" : null })}
          >
            <FormSelectItem value="surge">{t("runtimeRolloutSurge")}</FormSelectItem>
            <FormSelectItem value="replace">{t("runtimeRolloutReplace")}</FormSelectItem>
          </FormSelect>
        </Field>
        <Field id={id("termination-grace")} label={t("runtimeTerminationGrace")} hint={t("runtimeGracefulHint")}>
          <div className="grid grid-cols-2 gap-3">
            <Input
              id={id("termination-grace")} type="number" min={1} max={3600} className="font-mono"
              placeholder={String(ROLLOUT_DEFAULTS.termination_grace_seconds)}
              value={runtime.termination_grace_seconds ?? ""} onChange={seconds("termination_grace_seconds")}
            />
            <div className="space-y-1">
              <Input
                id={id("prestop-sleep")} type="number" min={0} max={600} className="font-mono"
                placeholder={String(ROLLOUT_DEFAULTS.prestop_sleep_seconds)} aria-label={t("runtimePrestopSleep")}
                value={runtime.prestop_sleep_seconds ?? ""} onChange={seconds("prestop_sleep_seconds")}
              />
              <p className="text-xs text-muted-foreground">{t("runtimePrestopSleep")}</p>
            </div>
          </div>
        </Field>
      </CollapsibleSection>

      <CollapsibleSection title={t("advancedPlacement")} summary={placementSummary || t("summaryDefault")} hint={t("advancedPlacementHint")}>
        <Field id={id("gpu-key")} label={t("gpuResourceKey")}>
          <Input id={id("gpu-key")} className="font-mono" value={value.gpu_resource_key} onChange={text("gpu_resource_key")} />
        </Field>
        <Field id={id("node-selector")} label={t("nodeSelector")}>
          <Area
            id={id("node-selector")} rows={2} value={nsText} placeholder="gpu-type=a100-80g"
            onChange={(v) => { setNsText(v); onChange({ node_selector: linesToMap(v) }); }}
          />
        </Field>
        <Field id={id("tolerations")} label={t("tolerations")}>
          <Area
            id={id("tolerations")} value={tolText} placeholder={"nvidia.com/gpu=present:NoSchedule\ndedicated=llm:NoExecute\nspot"}
            onChange={(v) => { setTolText(v); onChange({ tolerations: linesToTolerations(v) }); }}
          />
        </Field>
      </CollapsibleSection>
    </>
  );
}

/** Mirrors backend serving_probes defaults; shown as placeholders so an empty field reads as "default". */
export const READINESS_DEFAULTS: ProbeDefaults = {
  path: "/health", initial_delay_seconds: 10, period_seconds: 15, timeout_seconds: 3, failure_threshold: 3, success_threshold: 1,
};
export const LIVENESS_DEFAULTS: ProbeDefaults = {
  path: "/health", initial_delay_seconds: 10, period_seconds: 15, timeout_seconds: 3, failure_threshold: 3, success_threshold: 1,
};
/** The P/D default (STARTUP_DEFAULTS_PD); aggregated servings only get a startup probe when enabled. */
export const STARTUP_DEFAULTS: ProbeDefaults = {
  path: "/health", initial_delay_seconds: 10, period_seconds: 15, timeout_seconds: 3, failure_threshold: 120, success_threshold: 1,
};
/** Mirrors backend serving_rollout defaults. */
export const ROLLOUT_DEFAULTS: { rollout: RolloutMode; termination_grace_seconds: number; prestop_sleep_seconds: number } = {
  rollout: "surge", termination_grace_seconds: 120, prestop_sleep_seconds: 10,
};
/** `surge · grace 120s · preStop 10s` with the defaults filled in. */
export function rolloutSummary(runtime: RuntimeOptions | null | undefined): string {
  const r = runtime ?? {};
  return [
    r.rollout ?? ROLLOUT_DEFAULTS.rollout,
    `grace ${r.termination_grace_seconds ?? ROLLOUT_DEFAULTS.termination_grace_seconds}s`,
    `preStop ${r.prestop_sleep_seconds ?? ROLLOUT_DEFAULTS.prestop_sleep_seconds}s`,
  ].join(" · ");
}
/** What turning KV events on fills in: the llm-d precise prefix-cache guide's sockets. */
const KV_EVENTS_DEFAULTS = { endpoint: "tcp://*:5556", replay_endpoint: "tcp://*:5559" } as const;
/** vLLM's KVEventsConfig queue settings; placeholders are vLLM's defaults. */
const KV_QUEUE_FIELDS: { key: "buffer_steps" | "hwm" | "max_queue_size"; min: number; placeholder: string }[] = [
  { key: "buffer_steps", min: 1, placeholder: "10000" },
  { key: "hwm", min: 0, placeholder: "100000" },
  { key: "max_queue_size", min: 1, placeholder: "100000" },
];
const PROBE_NUMERIC: Exclude<keyof ProbeDefaults, "path">[] = [
  "initial_delay_seconds", "period_seconds", "timeout_seconds", "failure_threshold", "success_threshold",
];
/** Mirrors backend serving_probes.ProbeSpec: the server refuses anything above these. */
const PROBE_MAX: Record<Exclude<keyof ProbeDefaults, "path">, number> = {
  initial_delay_seconds: 3600, period_seconds: 3600, timeout_seconds: 600,
  failure_threshold: 2 ** 31 - 1, success_threshold: 100,
};
const PROBE_LABEL: Record<keyof ProbeDefaults, string> = {
  path: "probePath", initial_delay_seconds: "probeInitialDelay", period_seconds: "probePeriod",
  timeout_seconds: "probeTimeout", failure_threshold: "probeFailureThreshold", success_threshold: "probeSuccessThreshold",
};

function ProbeFields({
  idPrefix, kind, title, spec, defaults, onChange,
}: {
  idPrefix: string;
  kind: "readiness" | "liveness" | "startup";
  title: string;
  spec: ProbeSpec | null;
  defaults: ProbeDefaults;
  onChange: (key: keyof ProbeSpec, value: string) => void;
}) {
  const t = useTranslations("servingRecipes");
  const id = (k: string) => `${idPrefix}-probe-${kind}-${k}`;
  return (
    <div className={ROW_GRID}>
      <div className="text-xs leading-4 text-muted-foreground sm:pt-6">{title}</div>
      <div className="grid grid-cols-[repeat(auto-fit,minmax(4.75rem,1fr))] items-end gap-2">
        <div className="col-span-full flex gap-2">
          <div className="min-w-0 flex-1 space-y-0.5">
            <Label htmlFor={id("path")} className="text-xs font-normal text-muted-foreground">{t("probePath")}</Label>
            <Input
              id={id("path")} className="font-mono" placeholder={defaults.path}
              value={spec?.path ?? ""} onChange={(e) => onChange("path", e.target.value)}
            />
          </div>
          <div className="w-32 space-y-0.5">
            <Label htmlFor={id("port")} className="text-xs font-normal text-muted-foreground">{t("probePort")}</Label>
            <Input
              id={id("port")} type="number" min={1} max={65535} step={1} placeholder={t("probePortDefault")}
              value={spec?.port ?? ""} onChange={(e) => onChange("port", e.target.value)}
            />
          </div>
        </div>
        {PROBE_NUMERIC.map((k) => {
          const min = k === "initial_delay_seconds" ? 0 : 1;
          // Kubernetes takes a single success only on liveness and startup probes.
          const max = k === "success_threshold" && kind !== "readiness" ? 1 : PROBE_MAX[k];
          const current = spec?.[k];
          const outOfRange = current != null && (current < min || current > max);
          return (
            <div key={k} className="space-y-0.5">
              <Label htmlFor={id(k)} className="text-xs font-normal text-muted-foreground">{t(PROBE_LABEL[k])}</Label>
              <Input
                id={id(k)} type="number" min={min} max={max} step={1}
                aria-invalid={outOfRange || undefined} title={outOfRange ? t("probeRange", { min, max }) : undefined}
                placeholder={String(defaults[k])}
                value={current ?? ""} onChange={(e) => onChange(k, e.target.value)}
              />
            </div>
          );
        })}
      </div>
    </div>
  );
}
