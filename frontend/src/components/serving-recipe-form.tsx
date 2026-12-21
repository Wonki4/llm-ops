"use client";

import { useMemo, useState } from "react";
import { useDebounced } from "@/hooks/use-debounced";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowLeft, FileCode2, Loader2, ScrollText } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { useCreateServingRecipe, useGpuTypes, useUpdateServingRecipe } from "@/hooks/use-api";
import type { PdConfig, PdFramework, PdRoleOverride, PoolConfig, RecipeRouter, ServingEngine, ServingMode, ServingRecipe, ServingRecipeInput, StorageEntry } from "@/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { DEFAULT_ACCESS_LOG_EXCLUDE_PATHS, DEFAULT_ENGINE_ARGS, DEFAULT_ENV, DEFAULT_EXTRA_ARGS, ENGINES, ENGINE_DEFAULT_IMAGE, ENGINE_LABEL_KEY, extraArgsAfterEngineSwitch, missingToolCallParser } from "@/lib/serving-engines";
import { Field } from "@/components/engine-args-fields";
import { PoolConfigCards } from "@/components/pool-config-cards";
import { PdRolePanel } from "@/components/pd-role-panel";
import { PdTransferSettings } from "@/components/pd-transfer-settings";
import { RecipeRouterTab, useRecipeRouterBasis } from "@/components/recipe-router-tab";
import { RecipeYamlPanel, RecipeYamlPreview } from "@/components/recipe-yaml-preview";
import { FormCard, FormSection } from "@/components/form-section";
import { RecipeRepositoryIcon } from "@/components/recipe-repository-icon";
import { splitEngineArgs } from "@/lib/recipe-drafts";
import { defaultRouter, routerInputIssues, switchRouterMode } from "@/lib/llmd-router";
import { DEFAULT_PD_FRAMEWORK, defaultPdExtras, defaultSidecar, retargetPdExtras, PD_FRAMEWORKS, PD_ROLES, POOL_KEYS, effectiveRole, poolOf, type PdRole } from "@/lib/pd-serving";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";

export const RECIPES_HREF = "/admin/recipes";

const BLANK: ServingRecipeInput = {
  name: "", description: null, model_path: "", image: "", gpu_count: 1,
  gpu_resource_key: "nvidia.com/gpu", cpu_request: null, cpu_limit: null,
  memory_request: null, memory_limit: null, node_selector: null, tolerations: null,
  storages: [], vllm_extra_args: [...DEFAULT_EXTRA_ARGS.vllm], env: { ...DEFAULT_ENV },
  // Startup + liveness on (empty spec = backend defaults): liveness only starts once startup has passed.
  engine: "vllm", engine_args: DEFAULT_ENGINE_ARGS.vllm, probes: { liveness: {}, startup: {} }, gpu_type: null,
  serving_mode: "aggregated", pd_config: null, runtime: { shm_size_gi: 1, access_log_exclude_paths: [...DEFAULT_ACCESS_LOG_EXCLUDE_PATHS] },
};

const MODES: ServingMode[] = ["aggregated", "pd"];
const MODE_LABEL_KEY: Record<ServingMode, "modeAggregated" | "modePd"> = { aggregated: "modeAggregated", pd: "modePd" };
type PdTab = PdRole | "router";
const PD_TABS: PdTab[] = ["prefill", "decode", "router"];
const PD_TAB_LABEL: Record<PdTab, "pdTabPrefill" | "pdTabDecode" | "pdTabRouter"> = {
  prefill: "pdTabPrefill", decode: "pdTabDecode", router: "pdTabRouter",
};

function toInput(r: ServingRecipe): ServingRecipeInput {
  const { id, created_by, updated_by, created_at, updated_at, ...rest } = r;
  void id; void created_by; void updated_by; void created_at; void updated_at;
  return rest;
}

/** P/D recipes edit each pool's *effective* config (row + role), so older partial rows load complete. */
function withFullRoles(input: ServingRecipeInput): ServingRecipeInput {
  if (input.serving_mode !== "pd") return input;
  const pd: PdConfig = input.pd_config ?? {};
  return { ...input, pd_config: { ...pd, prefill: effectiveRole(input, pd.prefill), decode: effectiveRole(input, pd.decode) } };
}

/** Engine args without a form field (e.g. dropped from the list) move to the extra-args lines, base and pools alike. */
function withListedArgs(input: ServingRecipeInput): ServingRecipeInput {
  const engine: ServingEngine = input.engine === "sglang" ? "sglang" : "vllm";
  const out: ServingRecipeInput = { ...input, ...splitEngineArgs(engine, input.engine_args, input.vllm_extra_args).value };
  if (input.serving_mode !== "pd" || !input.pd_config) return out;
  const pd: PdConfig = { ...input.pd_config };
  for (const role of PD_ROLES) {
    const pool = pd[role];
    if (pool) pd[role] = { ...pool, ...splitEngineArgs("vllm", pool.engine_args, pool.vllm_extra_args).value };
  }
  return { ...out, pd_config: pd };
}

/** A pool entering P/D for the first time starts with the default P/D settings; one that has its own keeps them. */
function withPdDefaults(pool: PdRoleOverride, role: PdRole, pd: PdConfig): PdRoleOverride {
  const out = pool.pd_extras ? pool : { ...pool, pd_extras: defaultPdExtras(role, pd) };
  return role === "decode" && !out.sidecar ? { ...out, sidecar: defaultSidecar() } : out;
}

/** Page chrome shared by the create and edit routes. */
export function RecipePageHeader({ title, description, backHref = RECIPES_HREF, badge }: {
  title: string; description?: string; backHref?: string; badge?: React.ReactNode;
}) {
  const t = useTranslations("servingRecipes");
  return (
    <div>
      <Link href={backHref} className="text-sm text-muted-foreground hover:text-foreground inline-flex items-center gap-1">
        <ArrowLeft className="size-3.5" />{t("backToList")}
      </Link>
      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1">
        <h1 className="text-2xl font-bold flex items-center gap-2"><ScrollText className="size-5" />{title}</h1>
        {badge}
      </div>
      {description && <p className="text-muted-foreground mt-1">{description}</p>}
    </div>
  );
}

/**
 * Full-page serving recipe form. Creates when `recipe` is absent, updates
 * otherwise. Navigates back to the list on success.
 *
 * The recipe card (mode, engine, name, description) sits on top. An
 * aggregated recipe is followed by one set of pool cards; a prefill/decode
 * recipe by Prefill / Decode / Router tabs, each pool carrying its complete
 * config — nothing is shared between the pools but the recipe identity.
 *
 * `initial` pre-fills a new recipe (captured from a deployment); the caller
 * remounts with a `key` when it changes. `sourceDeploymentId` is sent on
 * create so the backend can point that deployment at the new recipe.
 */
export function ServingRecipeForm({
  recipe, initial, initialRepo, sourceDeploymentId, children, onDraftSubmit, submitLabel, cancelHref, draftPending,
}: {
  onDraftSubmit?: (body: ServingRecipeInput) => void;
  submitLabel?: string;
  cancelHref?: string;
  draftPending?: boolean;
  recipe?: ServingRecipe;
  initial?: Partial<ServingRecipeInput>;
  initialRepo?: string | null;
  sourceDeploymentId?: string | null;
  /** Rendered above the form: import notice, parser warnings. */
  children?: React.ReactNode;
}) {
  const t = useTranslations("servingRecipes");
  const tc = useTranslations("common");
  const ts = useTranslations("storages");
  const router = useRouter();
  const createMut = useCreateServingRecipe();
  const updateMut = useUpdateServingRecipe();
  const { data: gpuTypes } = useGpuTypes();
  const { release: defaultRelease, set: featureSet } = useRecipeRouterBasis();

  // Drafts from the reverse parser predate some fields; BLANK fills the gaps.
  const seed: ServingRecipeInput = withListedArgs(withFullRoles({ ...BLANK, hf_repo_id: initialRepo ?? null, ...(recipe ? toInput(recipe) : initial ?? {}) }));
  const [form, setForm] = useState<ServingRecipeInput>(seed);
  const [kvExtraText, setKvExtraText] = useState(() => {
    const extra = seed.pd_config?.kv_transfer_extra;
    return extra && Object.keys(extra).length ? JSON.stringify(extra, null, 2) : "";
  });
  const [pdTab, setPdTab] = useState<PdTab>("prefill");
  // A mode switch cleared a hand-written EPP config (shown on the router tab until the next edit), and a failed save shows field errors.
  const [advancedCleared, setAdvancedCleared] = useState(false);
  const [routerErrorsShown, setRouterErrorsShown] = useState(false);
  // Bumped when a pool's config is replaced wholesale (mode switch, copy) so its cards re-read their text areas.
  const [poolNonce, setPoolNonce] = useState<Record<PdRole | "base", number>>({ prefill: 0, decode: 0, base: 0 });
  // The request body being previewed as YAML (null = closed) and a nonce so each open remounts the dialog.
  const [previewBody, setPreviewBody] = useState<ServingRecipeInput | null>(null);
  const [previewNonce, setPreviewNonce] = useState(0);

  const saving = draftPending || createMut.isPending || updateMut.isPending;
  const isPd = form.serving_mode === "pd";
  const pd: PdConfig = form.pd_config ?? {};
  const repositoryId = form.hf_repo_id || (isPd ? pd.prefill?.model_path : form.model_path) || "";
  const repositoryOwner = /^([A-Za-z0-9_][A-Za-z0-9._-]*)\/[A-Za-z0-9_][A-Za-z0-9._-]*$/.exec(repositoryId)?.[1];
  const gpuTypeList = gpuTypes ?? [];

  const routerMode = form.serving_mode;
  const routerConfig: RecipeRouter | null = form.router ?? (featureSet ? defaultRouter(featureSet, routerMode) : null);
  function setRouterConfig(next: RecipeRouter) {
    setAdvancedCleared(false);
    setForm((f) => ({ ...f, router: next }));
  }

  function switchEngine(next: ServingEngine) {
    setForm((f) => {
      if (f.engine === next) return f;
      const otherDefault = ENGINE_DEFAULT_IMAGE[f.engine];
      const image = !f.image.trim() || f.image === otherDefault ? ENGINE_DEFAULT_IMAGE[next] : f.image;
      // Structured args are engine-specific (reset to the engine's defaults). Free-text extra args are the user's
      // and stay, except the old engine's default lines, which give way to the new engine's.
      const engineArgs = DEFAULT_ENGINE_ARGS[next];
      const extra = extraArgsAfterEngineSwitch(f.engine, next, f.vllm_extra_args);
      return { ...f, engine: next, engine_args: engineArgs ? { ...engineArgs } : null, vllm_extra_args: extra.length ? extra : null, image };
    });
    setPoolNonce((n) => ({ ...n, base: n.base + 1 }));
  }

  /** P/D needs vLLM: switching to it also switches the engine and seeds both pools from the aggregated cards. */
  function switchMode(next: ServingMode) {
    if (next === form.serving_mode) return;
    if (next === "pd") switchEngine("vllm");
    // The router's features are per mode: they reset to the new mode's defaults and a hand-written EPP config is cleared.
    setAdvancedCleared(!!form.router?.advanced);
    setForm((f) => {
      // Without the feature set the router falls back to the new mode's default once it loads.
      const modeRouter = featureSet ? switchRouterMode(f.router ?? defaultRouter(featureSet, f.serving_mode), featureSet, next) : null;
      if (next !== "pd") return { ...f, serving_mode: next, router: modeRouter };
      const pdc: PdConfig = f.pd_config ?? {};
      return {
        ...f,
        serving_mode: "pd",
        router: modeRouter,
        pd_config: {
          ...pdc,
          framework: pdc.framework ?? DEFAULT_PD_FRAMEWORK,
          prefill: withPdDefaults(effectiveRole(f, pdc.prefill), "prefill", pdc),
          decode: withPdDefaults(effectiveRole(f, pdc.decode), "decode", pdc),
        },
      };
    });
    setPoolNonce((n) => ({ ...n, prefill: n.prefill + 1, decode: n.decode + 1 }));
    setPdTab("prefill");
  }

  function setPd(patch: Partial<PdConfig>) {
    setForm((f) => ({ ...f, pd_config: { ...(f.pd_config ?? {}), ...patch } }));
  }
  function setRole(role: PdRole, value: PdRoleOverride) {
    setPd({ [role]: value });
  }
  function copyRole(into: PdRole) {
    const from: PdRole = into === "prefill" ? "decode" : "prefill";
    const src = pd[from] ?? {};
    setRole(into, {
      ...src,
      replicas: pd[into]?.replicas ?? src.replicas ?? 1,
      pd_extras: src.pd_extras ? retargetPdExtras(src.pd_extras, into) : src.pd_extras,
      sidecar: pd[into]?.sidecar ?? null, // the sidecar belongs to the decode pool; copying never moves it
    });
    setPoolNonce((n) => ({ ...n, [into]: n[into] + 1 }));
    toast.success(t("pdCopied", { role: from }));
  }

  // The live side panel renders what the form would send, a moment after typing stops.
  const routerIssueCount = useMemo(
    () => (routerConfig && featureSet && defaultRelease ? routerInputIssues(routerConfig, featureSet, defaultRelease.chart_version).length : 0),
    [routerConfig, featureSet, defaultRelease],
  );
  const draft = useMemo(
    () => recipeRequestBody(form, kvExtraText, { router: routerConfig, issues: routerIssueCount }),
    [form, kvExtraText, routerConfig, routerIssueCount],
  );
  const liveRecipe = useDebounced(draft.ok ? draft.body : null, 600);

  /** The request body for the current form, or null after toasting what is missing (the name only matters on save). */
  function buildBody({ requireName }: { requireName: boolean }): ServingRecipeInput | null {
    if (requireName && !form.name.trim()) {
      toast.error(t("requiredError"));
      return null;
    }
    if (draft.ok) return draft.body;
    toast.error(t(DRAFT_ERROR_KEY[draft.error]));
    if (draft.error === "router_input") setRouterErrorsShown(true);
    if (draft.tab) setPdTab(draft.tab);
    return null;
  }

  function openPreview() {
    const body = buildBody({ requireName: false });
    if (!body) return;
    setPreviewBody(body);
    setPreviewNonce((n) => n + 1);
  }

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const body = buildBody({ requireName: true });
    if (!body) return;
    if (onDraftSubmit) { onDraftSubmit(body); return; }
    const opts = {
      onSuccess: (saved: ServingRecipe) => {
        toast.success(recipe ? t("saveSuccess") : t("createSuccess"));
        for (const code of saved.warnings ?? []) toast.warning(ts(`warn_${code}`));
        const target = new URLSearchParams();
        const current = new URLSearchParams(window.location.search);
        for (const key of ["cluster", "ns"]) {
          const value = current.get(key);
          if (value) target.set(key, value);
        }
        router.push(`${RECIPES_HREF}/${encodeURIComponent(saved.id)}${target.size ? `?${target}` : ""}`);
      },
      onError: (err: unknown) => toast.error(err instanceof Error ? err.message : t("saveError")),
    };
    if (recipe) updateMut.mutate({ id: recipe.id, body }, opts);
    else createMut.mutate({ ...body, source_deployment_id: sourceDeploymentId ?? null }, opts);
  }

  const segment = (active: boolean) =>
    "rounded px-2.5 py-1 text-xs transition-colors disabled:cursor-not-allowed disabled:opacity-40 " +
    (active ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:text-foreground");

  const recipeSection = (
    <FormSection title={t("sectionRecipe")}>
      <Field id="recipe-hf-repo" label={t("hfRepo")} hint={t("hfRepoHint")}>
        <div className="flex items-center gap-2">
          {repositoryOwner && <RecipeRepositoryIcon owner={repositoryOwner} />}
          <Input id="recipe-hf-repo" className="font-mono" value={form.hf_repo_id ?? ""}
            placeholder="Qwen/Qwen3.5-32B" maxLength={256}
            onChange={e => setForm(f => ({ ...f, hf_repo_id: e.target.value.trim() || null }))} />
        </div>
      </Field>
      <Field id="recipe-mode" label={`${t("servingMode")} · ${t("engine")}`} hint={isPd ? `${t("modePdHint")} ${t("modeEngineLocked")}` : undefined}>
        <div className="flex flex-wrap items-center gap-2">
          <div id="recipe-mode" role="radiogroup" aria-label={t("servingMode")} className="inline-flex rounded-md border p-0.5">
            {MODES.map((m) => (
              <button
                key={m}
                type="button"
                role="radio"
                aria-checked={form.serving_mode === m}
                data-testid={`recipe-mode-${m}`}
                onClick={() => switchMode(m)}
                className={segment(form.serving_mode === m)}
              >
                {t(MODE_LABEL_KEY[m])}
              </button>
            ))}
          </div>
          <div id="recipe-engine" role="radiogroup" aria-label={t("engine")} className="inline-flex rounded-md border p-0.5">
            {ENGINES.map((e) => {
              const locked = isPd && e !== "vllm";
              return (
                <button
                  key={e}
                  type="button"
                  role="radio"
                  aria-checked={form.engine === e}
                  aria-disabled={locked}
                  disabled={locked}
                  onClick={() => switchEngine(e)}
                  className={segment(form.engine === e)}
                >
                  {t(ENGINE_LABEL_KEY[e])}
                </button>
              );
            })}
          </div>
        </div>
      </Field>
      {isPd && (
        <Field id="recipe-pd-framework" label={t("pdFramework")} hint={t("pdFrameworkHint")}>
          <FormSelect
            id="recipe-pd-framework"
            className="w-48"
            value={pd.framework ?? DEFAULT_PD_FRAMEWORK}
            onValueChange={(selectedValue) => setPd({ framework: selectedValue as PdFramework })}
          >
            {PD_FRAMEWORKS.map((f) => <FormSelectItem key={f.value} value={f.value}>{f.label}</FormSelectItem>)}
          </FormSelect>
        </Field>
      )}
      <Field id="recipe-name" label={t("recipeName")} hint={t("recipeNameHint")} required>
        <Input id="recipe-name" value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} />
      </Field>
      <Field id="recipe-description" label={t("description")}>
        <Input id="recipe-description" value={form.description ?? ""} onChange={(e) => setForm((f) => ({ ...f, description: e.target.value || null }))} />
      </Field>
    </FormSection>
  );

  return (
    <div className="xl:grid xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] xl:items-start xl:gap-6">
      <form onSubmit={handleSubmit} className={`space-y-4 ${COMPACT_CONTROLS}`}>
        {children}
        {isPd ? (
          <>
            <FormCard>{recipeSection}</FormCard>
            <Tabs value={pdTab} onValueChange={(v) => setPdTab(v as PdTab)} data-testid="recipe-pd-section">
              <TabsList className="w-full">
                {PD_TABS.map((tab) => (
                  <TabsTrigger key={tab} value={tab} data-testid={`recipe-pd-tab-${tab}`}>{t(PD_TAB_LABEL[tab])}</TabsTrigger>
                ))}
              </TabsList>
              {PD_ROLES.map((role) => (
                <TabsContent key={role} value={role} forceMount className="data-[state=inactive]:hidden">
                  <PdRolePanel
                    key={`${role}-${poolNonce[role]}`}
                    role={role}
                    value={pd[role] ?? {}}
                    gpuTypes={gpuTypeList}
                    onChange={(v) => setRole(role, v)}
                    onCopyFrom={() => copyRole(role)}
                  />
                </TabsContent>
              ))}
              <TabsContent value="router" forceMount className="space-y-4 data-[state=inactive]:hidden">
                <RecipeRouterTab
                  value={routerConfig} onChange={setRouterConfig} mode="pd" engine={form.engine}
                  advancedCleared={advancedCleared} showErrors={routerErrorsShown}
                />
                <PdTransferSettings
                  value={pd} onChange={setPd} kvExtraText={kvExtraText} onKvExtraChange={setKvExtraText}
                  poolsHaveSettings={PD_ROLES.every((r) => !!pd[r]?.pd_extras)}
                />
              </TabsContent>
            </Tabs>
          </>
        ) : (
          <FormCard>
            {recipeSection}
            <PoolConfigCards
              key={`base-${poolNonce.base}`}
              idPrefix="recipe"
              engine={form.engine}
              value={poolOf(form)}
              gpuTypes={gpuTypeList}
              onChange={({ storages, ...patch }) => setForm((f) => ({ ...f, ...patch, ...(storages !== undefined && { storages: storages ?? [] }) }))}
            />
          </FormCard>
        )}
        {!isPd && (
          <div data-testid="recipe-router-section" className="space-y-2">
            <h2 className="px-1 text-sm font-semibold">{t("pdTabRouter")}</h2>
            <RecipeRouterTab
              value={routerConfig} onChange={setRouterConfig} mode="aggregated" engine={form.engine}
              advancedCleared={advancedCleared} showErrors={routerErrorsShown}
            />
          </div>
        )}

        <div className="sticky bottom-0 z-10 -mx-1 flex items-center justify-end gap-2 bg-background/90 px-1 py-3 backdrop-blur">
          <Button type="button" variant="outline" size="sm" className="mr-auto xl:hidden" onClick={openPreview} data-testid="recipe-preview-yaml">
            <FileCode2 className="size-4" />{t("previewYaml")}
          </Button>
          <Button asChild type="button" variant="outline" size="sm" disabled={saving}>
            <Link href={cancelHref ?? RECIPES_HREF}>{tc("cancel")}</Link>
          </Button>
          <Button type="submit" size="sm" disabled={saving}>
            {saving && <Loader2 className="size-4 animate-spin" />}
            {submitLabel ?? (recipe ? t("save") : t("create"))}
          </Button>
        </div>
        <RecipeYamlPreview key={previewNonce} recipe={previewBody} onClose={() => setPreviewBody(null)} />
      </form>

      <aside
        className="hidden xl:sticky xl:top-4 xl:flex xl:h-[calc(100vh-2rem)] xl:flex-col xl:gap-2 xl:rounded-xl xl:border xl:bg-card xl:p-4 xl:shadow-sm"
        data-testid="recipe-yaml-side"
      >
        <h2 className="flex items-center gap-2 text-sm font-semibold"><FileCode2 className="size-4" />{t("previewYaml")}</h2>
        <RecipeYamlPanel
          recipe={liveRecipe}
          emptyText={draft.ok ? undefined : t(draft.error === "required" ? "previewLiveEmpty" : DRAFT_ERROR_KEY[draft.error])}
          fill
          className="flex-1"
        />
      </aside>
    </div>
  );
}

/** Text inputs and selects one step shorter than the app default, for the dense recipe form. */
const COMPACT_CONTROLS = "[&_input[data-slot=input]]:h-8 [&_select]:h-8";

type DraftError = "required" | "kv_extra" | "tool_parser" | "router_input" | "router_loading";
const DRAFT_ERROR_KEY: Record<DraftError, "requiredError" | "pdKvExtraInvalid" | "toolParserRequired" | "routerInputInvalid" | "routerLoading"> = {
  required: "requiredError", kv_extra: "pdKvExtraInvalid", tool_parser: "toolParserRequired",
  router_input: "routerInputInvalid", router_loading: "routerLoading",
};

type RequestBody =
  | { ok: true; body: ServingRecipeInput }
  | { ok: false; error: DraftError; tab?: PdTab };

/**
 * The create/update request body for the form, or why it cannot be built yet
 * (and which P/D tab holds the problem). Pure: the save path toasts, the live
 * preview just waits.
 */
function recipeRequestBody(
  form: ServingRecipeInput,
  kvExtraText: string,
  routerState: { router: RecipeRouter | null; issues: number },
): RequestBody {
  const keepStorages = (list: StorageEntry[] | null | undefined) => (list ?? []).filter((s) => s.storage_id);
  // A save replaces the whole recipe, so `router` is always sent (the mode's default when none was stored).
  // The backend refuses the retired `aggregated_router` key, even as null.
  const { aggregated_router: legacyRouter, ...rest } = form;
  void legacyRouter;
  const { router, issues } = routerState;
  const body: ServingRecipeInput = { ...rest, storages: keepStorages(form.storages), pd_config: null, router };
  const routerError = (tab?: PdTab): RequestBody | null =>
    !router ? { ok: false, error: "router_loading", tab } : issues > 0 ? { ok: false, error: "router_input", tab } : null;
  if (form.serving_mode !== "pd") {
    if (!form.image.trim() || !form.model_path.trim()) return { ok: false, error: "required" };
    if (form.engine === "vllm" && missingToolCallParser(form.engine_args, form.vllm_extra_args)) return { ok: false, error: "tool_parser" };
    return routerError() ?? { ok: true, body };
  }
  // `sidecar_image` left the backend with the release (rows saved before may still carry it).
  const { sidecar_image: legacySidecarImage, ...pd }: PdConfig & { sidecar_image?: unknown } = form.pd_config ?? {};
  void legacySidecarImage;
  const prefill = pd.prefill ?? {};
  const decode = pd.decode ?? {};
  for (const [role, pool] of [["prefill", prefill], ["decode", decode]] as const) {
    if (!pool.image?.trim() || !pool.model_path?.trim()) return { ok: false, error: "required", tab: role };
    if (missingToolCallParser(pool.engine_args, pool.vllm_extra_args)) return { ok: false, error: "tool_parser", tab: role };
  }
  let kvExtra: Record<string, unknown> | undefined;
  if (kvExtraText.trim()) {
    try {
      const parsed: unknown = JSON.parse(kvExtraText);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("not an object");
      kvExtra = parsed as Record<string, unknown>;
    } catch {
      return { ok: false, error: "kv_extra", tab: "router" };
    }
  }
  const pdRouterError = routerError("router");
  if (pdRouterError) return pdRouterError;
  // The row keeps the prefill pool's values as its representative copy (required
  // columns, list views); each pool's own config is what gets rendered. Except the
  // fields that add up: the loader (effectiveRole) and the backend (role_view) put
  // the row's extra args, engine args and env under each pool's, so a copy there
  // doubled prefill's args on every save and leaked them into decode.
  const representative: Partial<PoolConfig> = {};
  for (const k of POOL_KEYS) (representative as Record<string, unknown>)[k] = prefill[k] ?? null;
  representative.vllm_extra_args = null;
  representative.engine_args = null;
  representative.env = null;
  // Each pool always carries its own explicit storage list; the row keeps the prefill pool's list.
  const withStorages = (pool: PdRoleOverride): PdRoleOverride => ({ ...pool, storages: keepStorages(pool.storages) });
  return {
    ok: true,
    body: {
      ...body,
      ...representative,
      image: prefill.image ?? "",
      model_path: prefill.model_path ?? "",
      gpu_resource_key: prefill.gpu_resource_key ?? "nvidia.com/gpu",
      storages: keepStorages(prefill.storages),
      gpu_count: Math.max(prefill.gpu_count ?? 0, decode.gpu_count ?? 0),
      pd_config: { ...pd, prefill: withStorages(prefill), decode: withStorages(decode), kv_transfer_extra: kvExtra ?? {} },
    },
  };
}
