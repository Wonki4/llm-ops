import type { EngineArgs, RuntimeOptions, ServingEngine } from "@/types";

/**
 * Curated "main" launch flags per engine, shown as dedicated fields in the
 * recipe form. `key` is the bare CLI flag name; the backend renders
 * `{key: value}` generically (`--key value`, `--key` for true), so adding a
 * field here needs no server change.
 */
export const ENGINES: ServingEngine[] = ["vllm", "sglang"];

export const ENGINE_DEFAULT_IMAGE: Record<ServingEngine, string> = {
  vllm: "vllm/vllm-openai:latest",
  sglang: "lmsysorg/sglang:latest",
};

export const ENGINE_LABEL_KEY: Record<ServingEngine, "engineVllm" | "engineSglang"> = {
  vllm: "engineVllm",
  sglang: "engineSglang",
};

/** Applied at launch when an older recipe has no explicit setting. An empty list disables the filter. */
export const DEFAULT_ACCESS_LOG_EXCLUDE_PATHS = ["/health", "/metrics", "/v1/models"];

export function accessLogExcludePaths(runtime: RuntimeOptions | null | undefined): string[] {
  return runtime?.access_log_exclude_paths ?? DEFAULT_ACCESS_LOG_EXCLUDE_PATHS;
}

/** Mirrors the backend's effective launch args for the deployment details page. */
export function accessLogFilterArgs(engine: ServingEngine, runtime: RuntimeOptions | null | undefined, flags: string[]): string[] {
  const flag = engine === "vllm" ? "--disable-access-log-for-endpoints" : "--uvicorn-access-log-exclude-prefixes";
  if (flags.some((arg) => arg === flag || arg.startsWith(`${flag}=`))) return [];
  const paths = accessLogExcludePaths(runtime);
  if (!paths.length) return [];
  return engine === "vllm" ? [`${flag}=${paths.join(",")}`] : [flag, ...paths];
}

/** The switch that puts the cached-token count in `usage.prompt_tokens_details`. Mirrors the backend. */
export const CACHE_DETAILS_ARG: Record<ServingEngine, string> = {
  vllm: "enable-prompt-tokens-details",
  sglang: "enable-cache-report",
};

/** Structured flags a new recipe starts with (also re-applied when switching engine). */
export const DEFAULT_ENGINE_ARGS: Record<ServingEngine, EngineArgs | null> = {
  vllm: {
    "gpu-memory-utilization": 0.9, "enable-auto-tool-choice": true, "enable-prefix-caching": true,
    "enable-prompt-tokens-details": true,
  },
  sglang: { "enable-cache-report": true, "enable-metrics": true },
};

/**
 * Free-text extra-args lines a new recipe starts with (swapped for the new engine's when switching engine).
 * One line is one argv element, so a valued flag is `--flag=value`. SGLang already gets `--host 0.0.0.0` from the portal.
 */
export const DEFAULT_EXTRA_ARGS: Record<ServingEngine, string[]> = {
  vllm: ["--host=0.0.0.0", "--kv-cache-metrics"],
  sglang: [],
};

/**
 * Env a new recipe starts with: a fixed hash seed keeps prefix-cache block hashes stable across pods;
 * POD_IP is the pod's own IP (`fieldRef:<path>` renders as valueFrom.fieldRef).
 */
export const DEFAULT_ENV: Record<string, string> = { PYTHONHASHSEED: "0", POD_IP: "fieldRef:status.podIP" };

/**
 * vLLM refuses to start with --enable-auto-tool-choice but no --tool-call-parser.
 * True when a pool would hit that (the parser may also come from the free-text extra args).
 */
export function missingToolCallParser(args: EngineArgs | null | undefined, extraArgs: string[] | null | undefined): boolean {
  if (args?.["enable-auto-tool-choice"] !== true) return false;
  if (String(args["tool-call-parser"] ?? "").trim()) return false;
  return !(extraArgs ?? []).some((a) => a === "--tool-call-parser" || a.startsWith("--tool-call-parser="));
}

export type EngineArgField =
  | { key: string; type: "int"; min?: number; placeholder?: string }
  | { key: string; type: "float"; step: number; min?: number; max?: number; placeholder?: string }
  | { key: string; type: "text"; placeholder?: string }
  | { key: string; type: "bool"; defaultOn?: boolean }
  | { key: string; type: "select"; options: string[] }; // "" option = unset

export const ENGINE_ARG_FIELDS: Record<ServingEngine, EngineArgField[]> = {
  vllm: [
    { key: "tensor-parallel-size", type: "int", min: 1, placeholder: "1" },
    { key: "max-model-len", type: "int", min: 1, placeholder: "8192" },
    { key: "gpu-memory-utilization", type: "float", step: 0.01, min: 0, max: 1, placeholder: "0.9" },
    { key: "max-num-seqs", type: "int", min: 1, placeholder: "256" },
    { key: "max-num-batched-tokens", type: "int", min: 1, placeholder: "8192" },
    { key: "block-size", type: "int", min: 1, placeholder: "16" },
    { key: "served-model-name", type: "text", placeholder: "my-model" },
    { key: "reasoning-parser", type: "text" },
    { key: "tool-call-parser", type: "text" },
    { key: "enable-auto-tool-choice", type: "bool" },
    { key: "enable-prefix-caching", type: "bool" },
    { key: "enable-prompt-tokens-details", type: "bool", defaultOn: true },
    { key: "enable-chunked-prefill", type: "bool" },
    { key: "trust-remote-code", type: "bool" },
  ],
  sglang: [
    { key: "tp-size", type: "int", min: 1, placeholder: "1" },
    { key: "dp-size", type: "int", min: 1, placeholder: "1" },
    { key: "context-length", type: "int", min: 1, placeholder: "8192" },
    { key: "mem-fraction-static", type: "float", step: 0.01, min: 0, max: 1, placeholder: "0.88" },
    { key: "max-running-requests", type: "int", min: 1, placeholder: "256" },
    { key: "chunked-prefill-size", type: "int", min: 1, placeholder: "8192" },
    { key: "served-model-name", type: "text", placeholder: "my-model" },
    { key: "enable-metrics", type: "bool", defaultOn: true },
    { key: "enable-cache-report", type: "bool", defaultOn: true },
    { key: "disable-radix-cache", type: "bool" },
    { key: "trust-remote-code", type: "bool" },
    { key: "enable-torch-compile", type: "bool" },
  ],
};

/** i18n key for a flag's label: `tp-size` → `arg.tpSize`. */
export function argLabelKey(key: string): string {
  return "arg." + key.replace(/-([a-z0-9])/g, (_, c: string) => c.toUpperCase());
}

/** Mirror of the backend renderer, for display only (sorted keys; true → bare flag). */
export function engineArgsToFlags(args: EngineArgs | null | undefined): string[] {
  const out: string[] = [];
  for (const key of Object.keys(args ?? {}).sort()) {
    const value = (args as EngineArgs)[key];
    if (value === false || value === "" || value == null) continue;
    if (value === true) out.push(`--${key}`);
    else out.push(`--${key}`, String(value));
  }
  return out;
}

/**
 * Structured args with the engine's cached-token switch on, unless they say false. Mirrors the backend:
 * the default applies at launch, and a switch typed in the extra args stays there and is not repeated.
 */
export function withCacheDetails(
  engine: ServingEngine, args: EngineArgs | null | undefined, extraArgs: string[] | null | undefined,
): EngineArgs {
  const key = CACHE_DETAILS_ARG[engine];
  const typed = (extraArgs ?? []).includes(`--${key}`);
  return { ...args, [key]: typed ? false : (args?.[key] ?? true) };
}

/** Launch flags used when a recipe is applied, including the defaults older recipes inherit. */
export function configuredEngineFlags(
  engine: ServingEngine, args: EngineArgs | null | undefined, extraArgs: string[] | null | undefined,
): string[] {
  let extra = extraArgs ?? [];
  let structured: EngineArgs = { ...args };
  if (engine === "sglang") {
    const metricsFlag = "--enable-metrics";
    structured = { "enable-metrics": true, ...structured };
    if (extra.includes(metricsFlag)) structured["enable-metrics"] = true;
    extra = extra.filter((flag) => flag !== metricsFlag);
  }
  return [...engineArgsToFlags(withCacheDetails(engine, structured, extra)), ...extra];
}

/**
 * Free-text extra args after switching engine. The user's lines stay; the old engine's default lines and
 * default-on switches would stop the new engine from starting, so they give way to the new engine's defaults.
 */
export function extraArgsAfterEngineSwitch(
  from: ServingEngine, to: ServingEngine, extraArgs: string[] | null | undefined,
): string[] {
  const switches = ENGINE_ARG_FIELDS[from].flatMap((f) => (f.type === "bool" && f.defaultOn ? [`--${f.key}`] : []));
  const old = new Set([...DEFAULT_EXTRA_ARGS[from], ...switches]);
  const kept = (extraArgs ?? []).filter((a) => !old.has(a));
  return [...kept, ...DEFAULT_EXTRA_ARGS[to].filter((a) => !kept.includes(a))];
}
