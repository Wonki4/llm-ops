"use client";

import { useState } from "react";
import { Loader2, RefreshCw } from "lucide-react";
import { useTranslations } from "next-intl";

import { useDefaultNamespace, useK8sClusters, usePreviewServingRecipe } from "@/hooks/use-api";
import type { ServingRecipeInput, ServingRecipePreviewBody } from "@/types";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { ManifestYamlView } from "@/components/manifest-yaml-view";
import { RecipeKvCapacity, useRecipeCapacityScenario } from "@/components/recipe-kv-capacity";
import { cn } from "@/lib/utils";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";

const INGRESS_PLACEHOLDER = "<ingress-host>";

type Target = { clusterId: string; namespace: string; modelName: string };

/**
 * The K8s manifests a deploy of `recipe` would apply, rendered by the backend's
 * deploy path for a chosen cluster/namespace. A null `recipe` shows `emptyText`
 * (the form is not complete enough to render). `fill` stretches the YAML to the
 * parent's height (side panel); otherwise it scrolls within a fixed height.
 */
export function RecipeYamlPanel({
  recipe, emptyText, fill, className,
}: { recipe: ServingRecipeInput | null; emptyText?: string; fill?: boolean; className?: string }) {
  const t = useTranslations("servingRecipes");
  const ts = useTranslations("storages");
  const tc = useTranslations("savedRecipeCapacity");
  const { data: clusters } = useK8sClusters();

  const [clusterId, setClusterId] = useState("");
  const [namespace, setNamespace] = useState("");
  const [modelName, setModelName] = useState("");
  // What gets rendered; text fields apply on Enter / "Render again", the cluster on change.
  const [target, setTarget] = useState<Target>({ clusterId: "", namespace: "", modelName: "" });
  const defaultNs = useDefaultNamespace(clusterId);
  const [showCapacity, setShowCapacity] = useState(false);
  const { scenario, changeScenario, syncRecipeLimit } = useRecipeCapacityScenario();

  const body: ServingRecipePreviewBody | null = recipe
    ? {
        ...recipe,
        ...(showCapacity ? { capacity_scenario: scenario } : {}),
        cluster_id: target.clusterId || null,
        namespace: target.namespace.trim() || null,
        model_name: target.modelName.trim() || null,
      }
    : null;
  const preview = usePreviewServingRecipe(body);
  const capacity = preview.isPlaceholderData ? undefined : preview.data?.kv_capacity;
  if (showCapacity) syncRecipeLimit(capacity);
  const manifests = preview.data?.manifests ?? [];
  const isPd = recipe?.serving_mode === "pd";

  function apply(next: Partial<Target> = {}) {
    setTarget({ clusterId, namespace, modelName, ...next });
  }

  function warningText(w: string): string {
    const i = w.indexOf(":");
    const code = i < 0 ? w : w.slice(0, i);
    const claim = i < 0 ? "" : w.slice(i + 1);
    return ts.has(`warn_${code}`) ? ts(`warn_${code}`, { claim }) : w;
  }

  const onEnter = (e: React.KeyboardEvent) => { if (e.key === "Enter") { e.preventDefault(); apply(); } };
  const small = "h-8 text-xs";

  return (
    <div className={cn("flex min-h-0 flex-col gap-3", className)}>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-[1fr_1fr_1fr_auto] sm:items-end">
        <div className="space-y-1">
          <Label htmlFor="preview-cluster" className="text-[11px] font-normal text-muted-foreground">{t("deployCluster")}</Label>
          <FormSelect placeholder={t("deployClusterDefault")}
            id="preview-cluster"
            size="sm" className="w-full text-xs"
            value={clusterId}
            onValueChange={(selectedValue) => { setClusterId(selectedValue); apply({ clusterId: selectedValue }); }}
          >
            <FormSelectItem value="">{t("deployClusterDefault")}</FormSelectItem>
            {(clusters ?? []).map((c) => <FormSelectItem key={c.id} value={c.id}>{c.name}</FormSelectItem>)}
          </FormSelect>
        </div>
        <div className="space-y-1">
          <Label htmlFor="preview-namespace" className="text-[11px] font-normal text-muted-foreground">{t("deployNamespace")}</Label>
          <Input
            id="preview-namespace" className={small} value={namespace} placeholder={defaultNs}
            onChange={(e) => setNamespace(e.target.value)} onKeyDown={onEnter}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="preview-model-name" className="text-[11px] font-normal text-muted-foreground">{t("previewModelName")}</Label>
          <Input
            id="preview-model-name" className={small} value={modelName} placeholder={recipe?.name.trim() || "preview"}
            onChange={(e) => setModelName(e.target.value)} onKeyDown={onEnter}
          />
        </div>
        <Button type="button" size="sm" variant="outline" onClick={() => { apply(); if (target.clusterId === clusterId && target.namespace === namespace && target.modelName === modelName) void preview.rerender().catch(() => undefined); }} disabled={!recipe || preview.isFetching} title={t("previewRender")}>
          {preview.isFetching ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
          <span className="sm:sr-only xl:not-sr-only">{t("previewRender")}</span>
        </Button>
      </div>

      {recipe && <div className="flex gap-1">
        <Button type="button" size="xs" variant={showCapacity ? "ghost" : "secondary"}
          aria-pressed={!showCapacity} onClick={() => setShowCapacity(false)}>YAML</Button>
        <Button type="button" size="xs" variant={showCapacity ? "secondary" : "ghost"}
          aria-pressed={showCapacity} onClick={() => setShowCapacity(true)}>{tc("capacity")}</Button>
      </div>}
      {!showCapacity && <p className="text-[11px] text-muted-foreground">
        {isPd ? <>{t("previewPdRouterNote")} {t("previewModelNameNote")}</> : t("previewIngressNote", { host: INGRESS_PLACEHOLDER })}
      </p>}

      {!recipe ? (
        <div className="flex flex-1 items-center justify-center rounded-md border border-dashed p-6 text-center text-xs text-muted-foreground">
          {emptyText}
        </div>
      ) : preview.isError ? (
        <p className="text-xs text-destructive" data-testid="recipe-yaml-preview-error">
          {t("previewError")}: {preview.error instanceof Error ? preview.error.message : String(preview.error)}
        </p>
      ) : preview.isPending ? (
        <div className="h-64 animate-pulse rounded-md bg-muted" />
      ) : (
        <>
          {(preview.data?.warnings ?? []).length > 0 && (
            <ul className="space-y-1 rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs" data-testid="recipe-yaml-preview-warnings">
              {preview.data!.warnings.map((w) => <li key={w}>{warningText(w)}</li>)}
            </ul>
          )}
          {!showCapacity && preview.data?.router_images && (
            <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-2 gap-y-1 text-xs">
              <dt>{t("routerEppImage")}</dt><dd className="break-all font-mono">{preview.data.router_images.epp}</dd>
              <dt>{t("routerEnvoyImage")}</dt><dd className="break-all font-mono">{preview.data.router_images.envoy}</dd>
            </dl>
          )}
          {showCapacity ? (
            <div className={cn("min-h-0 overflow-y-auto", fill ? "flex-1" : "max-h-[55vh]")} aria-busy={preview.isFetching}>
              <RecipeKvCapacity data={capacity} scenario={scenario} onChange={changeScenario} />
            </div>
          ) : <ManifestYamlView manifests={manifests} fill={fill} refreshing={preview.isFetching} />}
        </>
      )}
    </div>
  );
}

/** The panel in a dialog, for screens too narrow for the side panel. `recipe` null = closed. */
export function RecipeYamlPreview({ recipe, onClose }: { recipe: ServingRecipeInput | null; onClose: () => void }) {
  const t = useTranslations("servingRecipes");
  return (
    <Dialog open={!!recipe} onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="sm:max-w-4xl" data-testid="recipe-yaml-preview">
        <DialogHeader>
          <DialogTitle>{t("previewTitle")}</DialogTitle>
          <DialogDescription>{t("previewDescription")}</DialogDescription>
        </DialogHeader>
        <RecipeYamlPanel recipe={recipe} />
      </DialogContent>
    </Dialog>
  );
}
