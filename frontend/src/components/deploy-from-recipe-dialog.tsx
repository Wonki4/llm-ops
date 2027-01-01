"use client";

import { useMemo, useState, type FormEvent } from "react";
import Link from "next/link";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { useCreateDeployment, useDefaultNamespace, useGpuNodes, useGpuProfiles, useLlmdFeatureSets, useLlmdReleases, useServingRecipes } from "@/hooks/use-api";
import type { CreateDeploymentBody, PdConfig, ServingRecipe } from "@/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog";
import { DeploymentScopeFields } from "@/components/deployment-scope-fields";
import { RegistrationPreview, useRegistrationPreview } from "@/components/litellm-registration-preview";
import { StorageResolutionPreview, recipeStorageIds } from "@/components/storage-resolution-preview";
import { isValidNamespace } from "@/lib/k8s-names";
import { DeployRecipeBrowser, SelectedRecipe } from "@/components/deploy-recipe-browser";
import { PORTAL_CLUSTER, type ServingScope } from "@/lib/serving-scope";
import { mapToLines, resolvePlacementPreview, tolerationsToLines } from "@/lib/placement";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { LlmdReleasePicker } from "@/components/llmd-release-picker";
import { RouterFeatureBadges, useFeatureLabel } from "@/components/llmd-router-features";
import { useWarningText } from "@/hooks/use-warning-text";
import { cleanTags, deployBlockers } from "@/lib/llmd-router";
import { holdOf, toFix, type DeployField } from "@/lib/deploy-form";

export function AdminDeployFromRecipeButton({ scope }: { scope: ServingScope }) {
  const t = useTranslations("teamServing");
  const [open, setOpen] = useState(false);
  const [recipe, setRecipe] = useState<ServingRecipe | null>(null);
  function changeOpen(next: boolean) {
    setOpen(next);
    if (!next) setRecipe(null);
  }
  return <Dialog open={open} onOpenChange={changeOpen}>
    <DialogTrigger asChild><Button>{t("deployFromRecipe")}</Button></DialogTrigger>
    {open && (recipe
      ? <RecipeDeploymentContent key={recipe.id} recipe={recipe} initialScope={scope} onSelectRecipe={setRecipe} onClose={() => changeOpen(false)} />
      : <RecipePicker onSelect={setRecipe} />)}
  </Dialog>;
}

function RecipePicker({ initialRepo, onSelect }: { initialRepo?: string; onSelect: (recipe: ServingRecipe) => void }) {
  const t = useTranslations();
  const recipes = useServingRecipes();
  return <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-3xl">
    <DialogHeader>
      <DialogTitle>{t("teamServing.deployFromRecipe")}</DialogTitle>
      <DialogDescription>{t("servingRecipes.pickForDeploy")}</DialogDescription>
    </DialogHeader>
    {recipes.isPending && <p role="status">{t("common.loading")}</p>}
    {recipes.isError && <p role="alert">{recipes.error.message}</p>}
    {recipes.data?.length === 0 && <div className="space-y-3">
      <p>{t("servingRecipes.empty")}</p>
      <Button asChild variant="outline"><Link href="/admin/recipes/new">{t("servingRecipes.newRecipe")}</Link></Button>
    </div>}
    {!!recipes.data?.length && <DeployRecipeBrowser recipes={recipes.data} initialRepo={initialRepo} onSelect={onSelect} />}
  </DialogContent>;
}

export function DeployFromRecipeDialog({
  recipe,
  onClose,
}: {
  recipe: ServingRecipe | null;
  onClose: () => void;
}) {
  return <Dialog open={!!recipe} onOpenChange={open => { if (!open) onClose(); }}>
    {recipe && <RecipeDeploymentContent key={recipe.id} recipe={recipe} onClose={onClose} />}
  </Dialog>;
}

/** The elements to go to when a field has to be filled in. */
const FIELD_IDS: Record<DeployField, string> = {
  release: "llmd-release", model: "deploy-model-name", namespace: "deploy-namespace", gpu: "deploy-gpu-type", host: "deploy-host",
};

function RecipeDeploymentContent({ recipe, initialScope, onSelectRecipe, onClose }: {
  recipe: ServingRecipe;
  initialScope?: ServingScope;
  onSelectRecipe?: (recipe: ServingRecipe) => void;
  onClose: () => void;
}) {
  const t = useTranslations("servingRecipes");
  const tr = useTranslations("adminDeployments");
  const tc = useTranslations("common");
  const warningText = useWarningText();
  const deployLabel = useTranslations("teamServing");
  const createDep = useCreateDeployment();
  const tl = useTranslations("llmd.deploy");
  const featureLabel = useFeatureLabel();
  const releases = useLlmdReleases();
  const featureSets = useLlmdFeatureSets();
  const [releaseId, setReleaseId] = useState<string | null>(null);
  const [imageTags, setImageTags] = useState<Record<string, string>>({});
  const [choosingRecipe, setChoosingRecipe] = useState(false);
  const [tried, setTried] = useState(false); // what is missing is told after the first try

  const isPd = recipe.serving_mode === "pd";
  const [modelName, setModelName] = useState("");
  const [namespace, setNamespace] = useState(initialScope?.ns ?? "");
  const [clusterId, setClusterId] = useState(initialScope?.cluster === PORTAL_CLUSTER ? "" : initialScope?.cluster ?? "");
  const [ingressHost, setIngressHost] = useState("");
  const [ingressPath, setIngressPath] = useState("/");
  const [ingressClass, setIngressClass] = useState("nginx");
  const [replicas, setReplicas] = useState(1);
  // P/D: one replica count per pool, seeded from the recipe's role overrides.
  const [prefillReplicas, setPrefillReplicas] = useState(recipe.pd_config?.prefill?.replicas ?? 1);
  const [decodeReplicas, setDecodeReplicas] = useState(recipe.pd_config?.decode?.replicas ?? 1);
  const [storageBlocked, setStorageBlocked] = useState(false);
  const [gpuTypeChoice, setGpuTypeChoice] = useState<string | null>(null); // null = follow the recipe
  const gpuType = gpuTypeChoice ?? recipe.gpu_type ?? "";
  const setGpuType = (v: string) => setGpuTypeChoice(v);

  const clusterKey = clusterId || null;
  // Blank = the cluster's default namespace; the backend resolves it the same way.
  const defaultNs = useDefaultNamespace(clusterId);
  const nsTyped = namespace.trim();
  const nsInvalid = !!nsTyped && !isValidNamespace(nsTyped);
  const effectiveNs = nsTyped || defaultNs;
  const { data: profilesData } = useGpuProfiles(clusterKey);
  const nodes = useGpuNodes(clusterKey);
  const profiles = useMemo(() => (profilesData?.profiles ?? []).filter((p) => p.enabled), [profilesData]);
  const needsGpu = isPd
    ? Math.max(recipe.gpu_count ?? 0, recipe.pd_config?.prefill?.gpu_count ?? 0, recipe.pd_config?.decode?.gpu_count ?? 0) > 0
    : (recipe.gpu_count ?? 0) > 0;
  const hasProfiles = profiles.length > 0;
  const selected = profiles.find((p) => p.name === gpuType) ?? null;
  const gpuTypeMissing = needsGpu && hasProfiles && !selected;

  // Free/total per profile from the live scan, keyed by label value.
  const availability = useMemo(() => {
    const out: Record<string, { available: number; total: number }> = {};
    for (const g of nodes.data?.groups ?? []) {
      if (!g.label_value) continue;
      for (const p of profiles) {
        if (p.label_value !== g.label_value) continue;
        out[p.name] = { available: g.available[p.gpu_resource_key] ?? 0, total: g.allocatable[p.gpu_resource_key] ?? 0 };
      }
    }
    return out;
  }, [nodes.data, profiles]);

  const preview = useMemo(() => {
    return resolvePlacementPreview(selected, {
      node_selector: recipe.node_selector, tolerations: recipe.tolerations, gpu_resource_key: recipe.gpu_resource_key,
    });
  }, [recipe, selected]);

  const pdConfig: PdConfig | null = isPd
    ? {
        ...(recipe.pd_config ?? {}),
        prefill: { ...(recipe.pd_config?.prefill ?? {}), replicas: prefillReplicas },
        decode: { ...(recipe.pd_config?.decode ?? {}), replicas: decodeReplicas },
      }
    : null;
  const release = releases.data?.find((r) => r.id === releaseId) ?? null;
  const blockers = deployBlockers(recipe.router, release, featureSets.data, isPd ? "pd" : "aggregated");
  const body: CreateDeploymentBody = {
    model_name: modelName.trim(),
    // The call name and API base default on the server; model management changes them later.
    litellm_api_base: null,
    litellm_model_name: null,
    cluster_id: clusterId || null,
    recipe_id: recipe.id,
    namespace: nsTyped || null,
    image: recipe.image,
    replicas: isPd ? decodeReplicas : replicas,
    gpu_count: recipe.gpu_count,
    gpu_resource_key: recipe.gpu_resource_key,
    cpu_request: recipe.cpu_request,
    cpu_limit: recipe.cpu_limit,
    memory_request: recipe.memory_request,
    memory_limit: recipe.memory_limit,
    node_selector: recipe.node_selector,
    tolerations: recipe.tolerations,
    storages: recipe.storages ?? [],
    model_path: recipe.model_path,
    vllm_extra_args: recipe.vllm_extra_args,
    env: recipe.env,
    engine: recipe.engine,
    engine_args: recipe.engine_args,
    probes: recipe.probes ?? null,
    gpu_type: hasProfiles ? (gpuType || null) : (recipe.gpu_type ?? null),
    ingress_host: ingressHost.trim(),
    ingress_path: isPd ? "/" : ingressPath.trim() || "/",
    ingress_class: isPd ? (recipe.pd_config?.router?.ingress_class ?? "nginx") : ingressClass.trim() || "nginx",
    serving_mode: recipe.serving_mode ?? "aggregated",
    pd_config: pdConfig,
    runtime: recipe.runtime ?? null,
    llmd_release_id: releaseId,
    llmd_image_tags: cleanTags(imageTags),
  };
  const registration = useRegistrationPreview(
    "/api/model-deployments/registration-preview",
    body.model_name && body.ingress_host && !nsInvalid ? body : null,
  );

  const open = toFix({ releaseId, modelName, namespaceInvalid: nsInvalid, gpuTypeMissing, ingressHost });
  const hold = open.length > 0 ? null : holdOf({
    featuresMissing: blockers.length > 0,
    storageBlocked,
    previewFailed: !!registration.error,
    checking: featureSets.isPending || !registration.data,
  });
  const missing = (field: DeployField) => (tried && open.includes(field) ? t("deployFieldRequired") : undefined);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (createDep.isPending || hold) return;
    if (open.length > 0) {
      setTried(true);
      document.getElementById(FIELD_IDS[open[0]])?.focus();
      return;
    }
    createDep.mutate(body, {
      onSuccess: (res) => {
        toast.success(t("deploySuccess"));
        (res.warnings ?? []).forEach((w) => toast.warning(warningText(w)));
        onClose();
      },
      onError: (e) => toast.error(e instanceof Error ? e.message : t("deployError")),
    });
  }

  if (choosingRecipe && onSelectRecipe) {
    return <RecipePicker initialRepo={recipe.hf_repo_id ?? ""} onSelect={next => {
      onSelectRecipe(next);
      setChoosingRecipe(false);
    }} />;
  }
  return (
      <DialogContent className="max-h-[90dvh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{onSelectRecipe ? deployLabel("deployFromRecipe") : t("deployTitle", { name: recipe.name })}</DialogTitle>
          <DialogDescription>{recipe.model_path}</DialogDescription>
        </DialogHeader>
        {onSelectRecipe && <SelectedRecipe recipe={recipe} onChange={() => setChoosingRecipe(true)} disabled={createDep.isPending} />}
        <form className="grid min-w-0 gap-4" noValidate onSubmit={submit}>
        <div className="space-y-3 rounded-md border p-3" data-testid="deploy-release">
          <LlmdReleasePicker
            value={releaseId} onChange={setReleaseId} tags={imageTags} onTagsChange={setImageTags}
            showSidecar={isPd} showTags
            preferredReleaseId={recipe.validation?.llmd_release_id} preferredLabel={tl("validatedRelease")}
            required missing={missing("release")}
          />
          <div className="space-y-1">
            <div className="text-xs text-muted-foreground">{tl("recipeFeatures")}</div>
            <RouterFeatureBadges router={recipe.router} />
          </div>
          {blockers.length > 0 && (
            <div role="alert" className="space-y-1 rounded-md border border-destructive/40 bg-destructive/10 p-3 text-xs text-destructive" data-testid="deploy-blocked">
              <p className="font-medium">{tl("blockedTitle")}</p>
              <ul className="list-inside list-disc">
                {blockers.map((key) => (
                  <li key={key}>
                    {key === "advanced"
                      ? tl("blockedAdvanced", { set: recipe.router?.advanced?.feature_set ?? "" })
                      : tl("blockedFeature", { feature: featureLabel(key) })}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
        {isPd && <p className="rounded-md border bg-muted/30 px-3 py-2 text-xs text-muted-foreground" data-testid="deploy-pd-note">{t("deployPdNote")}</p>}
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label={t("deployModelName")} id={FIELD_IDS.model} required error={missing("model")} span2>
            <Input id={FIELD_IDS.model} aria-required aria-invalid={!!missing("model")} value={modelName} onChange={(e) => setModelName(e.target.value)} />
          </Field>
          <div className="sm:col-span-2"><DeploymentScopeFields clusterId={clusterId} namespace={namespace}
            onClusterChange={id => { setClusterId(id); setGpuTypeChoice(null); }} onNamespaceChange={setNamespace} />
            {nsInvalid && <p className="text-xs text-destructive">{t("deployNamespaceInvalid")}</p>}
          </div>
          <Field label={t("deployGpuType")} id={hasProfiles ? FIELD_IDS.gpu : undefined} required={needsGpu && hasProfiles} span2>
            {hasProfiles ? (
              <>
                <FormSelect placeholder={t("deployGpuTypeNone")}
                  id={FIELD_IDS.gpu}
                  className="w-full"
                  value={selected ? gpuType : ""}
                  onValueChange={(selectedValue) => setGpuType(selectedValue)}
                >
                  <FormSelectItem value="">{t("deployGpuTypeNone")}</FormSelectItem>
                  {profiles.map((p) => {
                    const a = availability[p.name];
                    const label = a ? `${p.name} · ${t("deployAvailable", { available: a.available, total: a.total })}` : p.name;
                    return <FormSelectItem key={p.id} value={p.name}>{label}</FormSelectItem>;
                  })}
                </FormSelect>
                {gpuTypeMissing && <p className="text-xs text-destructive">{t("deployGpuTypeRequired")}</p>}
              </>
            ) : (
              <p className="text-xs text-muted-foreground">{t("deployGpuTypeNoProfiles")}</p>
            )}
          </Field>
          {isPd ? (
            <>
              <Field label={t("deployRouterHost")} id={FIELD_IDS.host} required error={missing("host")} span2>
                <Input id={FIELD_IDS.host} aria-required aria-invalid={!!missing("host")} value={ingressHost} onChange={(e) => setIngressHost(e.target.value)} />
                <p className="text-xs text-muted-foreground">{t("deployRouterHostHint", { name: modelName.trim() || "<model>" })}</p>
              </Field>
              <Field label={t("deployPrefillReplicas")} id="deploy-prefill-replicas">
                <Input id="deploy-prefill-replicas" type="number" min={0} value={prefillReplicas} onChange={(e) => setPrefillReplicas(Number(e.target.value))} />
              </Field>
              <Field label={t("deployDecodeReplicas")} id="deploy-decode-replicas">
                <Input id="deploy-decode-replicas" type="number" min={0} value={decodeReplicas} onChange={(e) => setDecodeReplicas(Number(e.target.value))} />
              </Field>
            </>
          ) : (
            <>
              <Field label={t("deployIngressHost")} id={FIELD_IDS.host} required error={missing("host")} span2>
                <Input id={FIELD_IDS.host} aria-required aria-invalid={!!missing("host")} value={ingressHost} onChange={(e) => setIngressHost(e.target.value)} />
              </Field>
              <Field label={t("deployIngressPath")} id="deploy-ingress-path"><Input id="deploy-ingress-path" value={ingressPath} onChange={(e) => setIngressPath(e.target.value)} /></Field>
              <Field label={t("deployIngressClass")} id="deploy-ingress-class"><Input id="deploy-ingress-class" value={ingressClass} onChange={(e) => setIngressClass(e.target.value)} /></Field>
              <Field label={t("deployReplicas")} id="deploy-replicas"><Input id="deploy-replicas" type="number" min={0} value={replicas} onChange={(e) => setReplicas(Number(e.target.value))} /></Field>
            </>
          )}
          {preview && (preview.node_selector || preview.tolerations || selected) && (
            <div className="sm:col-span-2 rounded-md border bg-muted/30 p-3 text-xs">
              <div className="mb-1 font-medium">{t("resolvedPlacement")}</div>
              <div className="grid grid-cols-1 gap-1 font-mono sm:grid-cols-3">
                <div><span className="text-muted-foreground">nodeSelector</span><br />{mapToLines(preview.node_selector) || "-"}</div>
                <div><span className="text-muted-foreground">tolerations</span><br />{tolerationsToLines(preview.tolerations) || "-"}</div>
                <div><span className="text-muted-foreground">resources</span><br />{recipe.gpu_count} × {preview.gpu_resource_key}</div>
              </div>
            </div>
          )}
          <StorageResolutionPreview
            storageIds={recipeStorageIds(recipe)}
            clusterId={clusterId || null}
            namespace={effectiveNs}
            onBlockedChange={setStorageBlocked}
          />
        </div>
        <div className="space-y-2">
          <RegistrationPreview preview={registration} clusterOnly />
          <p className="text-xs text-muted-foreground" data-testid="deploy-registration-note">{tr("deployRegistrationNote")}</p>
        </div>
        <DialogFooter className="sm:items-center">
          <p role="status" className="text-xs text-muted-foreground sm:mr-auto">{hold && t(`deployHold_${hold}`)}</p>
          <Button type="button" variant="outline" onClick={onClose} disabled={createDep.isPending}>{tc("cancel")}</Button>
          <Button type="submit" disabled={createDep.isPending || !!hold}>{t("deploySubmit")}</Button>
        </DialogFooter>
        </form>
      </DialogContent>
  );
}

function Field({ label, id, required, error, span2, children }: {
  label: string; id?: string; required?: boolean; error?: string; span2?: boolean; children: React.ReactNode;
}) {
  return (
    <div className={span2 ? "space-y-1 sm:col-span-2" : "space-y-1"}>
      <Label htmlFor={id}>{label}{required && <span aria-hidden className="text-destructive"> *</span>}</Label>
      {children}
      {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
    </div>
  );
}
