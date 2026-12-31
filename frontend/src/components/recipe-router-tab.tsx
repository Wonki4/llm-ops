"use client";

import { useState } from "react";
import { AlertTriangle, FileCode2, Loader2, Lock, RotateCcw, Wand2 } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { useLlmdFeatureSets, useLlmdReleases, useRouterRender } from "@/hooks/use-api";
import {
  featureLabelKey, inputGatedByChart, resourceValue, routerInputIssues, setFeatureInput, setResource,
  toggleFeature, unknownFeatureKeys, defaultRouter, type RouterMode,
} from "@/lib/llmd-router";
import type { LlmdFeature, LlmdFeatureSet, LlmdInputField, LlmdRelease, RecipeRouter, RouterRenderResult, ServingEngine } from "@/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Area, Field } from "@/components/engine-args-fields";
import { FormCard, FormSection } from "@/components/form-section";

/**
 * The default release and its feature set: what the recipe's router is checked and rendered against.
 * The recipe form and the tab both read it (one cached query each).
 */
export function useRecipeRouterBasis(): {
  release: LlmdRelease | null;
  set: LlmdFeatureSet | null;
  isLoading: boolean;
  error: Error | null;
} {
  const releases = useLlmdReleases();
  const sets = useLlmdFeatureSets();
  const release = releases.data?.find((r) => r.is_default && !r.archived) ?? null;
  const set = release ? sets.data?.find((s) => s.name === release.feature_set) ?? null : null;
  const error = releases.error ?? sets.error ?? (releases.data && !release ? new Error("no default release") : null)
    ?? (release && sets.data && !set ? new Error(`unknown feature set ${release.feature_set}`) : null);
  return { release, set, isLoading: releases.isLoading || sets.isLoading, error };
}

export interface RecipeRouterTabProps {
  /** The recipe's router; null means the mode's default (shown, and sent on save). */
  value: RecipeRouter | null;
  onChange: (router: RecipeRouter) => void;
  mode: RouterMode;
  engine: ServingEngine;
  /** A mode switch cleared a hand-written EPP config; say so until the next edit. */
  advancedCleared?: boolean;
  /** Show field errors (the user tried to save). */
  showErrors?: boolean;
}

export function RecipeRouterTab({ value, onChange, mode, engine, advancedCleared, showErrors }: RecipeRouterTabProps) {
  const t = useTranslations("servingRecipes.routerTab");
  const { release, set, isLoading, error } = useRecipeRouterBasis();
  const render = useRouterRender();
  const [rendered, setRendered] = useState<{ result: RouterRenderResult; key: string } | null>(null);

  if (isLoading) {
    return <FormCard data-testid="recipe-router-tab"><div className="m-5 h-24 animate-pulse rounded-md bg-muted" aria-busy="true" /></FormCard>;
  }
  if (error || !release || !set) {
    return (
      <FormCard data-testid="recipe-router-tab">
        <p role="alert" className="px-5 py-4 text-sm text-destructive">{t("loadFailed", { message: error?.message ?? "" })}</p>
      </FormCard>
    );
  }

  const router: RecipeRouter = value ?? defaultRouter(set, mode);
  const locked = !!router.advanced;
  const advancedMismatch = !!router.advanced && router.advanced.feature_set !== set.name;
  const unknown = unknownFeatureKeys(router, set);
  const available = set.features.filter((f) => f.modes.includes(mode));
  const issues = showErrors ? routerInputIssues(router, set, release.chart_version) : [];
  const singleEpp = Object.keys(router.features).some((k) => set.features.find((f) => f.key === k)?.single_epp);
  const preciseOn = "precise_prefix_cache" in router.features;
  const showProxy = !!release.envoy_repository || router.proxy.resources !== undefined;
  const renderKey = JSON.stringify([router, mode, engine]);
  const body = { serving_mode: mode, engine, router };

  function startAdvanced() {
    render.mutate(body, {
      onSuccess: (r) => onChange({ ...router, advanced: { feature_set: set!.name, epp_config: r.epp_config_yaml } }),
      onError: (e) => toast.error(e instanceof Error ? e.message : t("renderFailed")),
    });
  }
  function preview() {
    render.mutate(body, {
      onSuccess: (result) => setRendered({ result, key: renderKey }),
      onError: (e) => toast.error(e instanceof Error ? e.message : t("renderFailed")),
    });
  }
  const setEppReplicas = (raw: string) => {
    const n = Math.floor(Number(raw));
    onChange({ ...router, epp: { ...router.epp, replicas: Number.isFinite(n) && n >= 1 ? n : 1 } });
  };

  return (
    <FormCard data-testid="recipe-router-tab">
      <FormSection title={t("featuresTitle")} hint={t("featuresHint", { release: release.name, set: set.name })}>
        {advancedMismatch && (
          <p role="status" className="flex items-start gap-1.5 text-xs text-amber-700 dark:text-amber-400" data-testid="router-advanced-mismatch">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
            {t("advancedMismatch", { saved: router.advanced?.feature_set ?? "", current: set.name })}
          </p>
        )}
        {advancedCleared && (
          <p role="status" className="text-xs text-muted-foreground" data-testid="router-advanced-cleared">{t("advancedCleared")}</p>
        )}
        <div className="space-y-2">
          {available.map((feature) => (
            <FeatureRow
              key={feature.key}
              feature={feature}
              router={router}
              set={set}
              mode={mode}
              locked={locked}
              chartVersion={release.chart_version}
              errors={issues.filter((i) => i.feature === feature.key)}
              onChange={onChange}
            />
          ))}
          {unknown.map((key) => (
            <div key={key} className="flex flex-wrap items-center gap-2 rounded-md border border-dashed p-3 text-sm" data-testid={`router-unknown-${key}`}>
              <span className="font-mono text-xs">{key}</span>
              <Badge variant="outline">{t("unknownBadge")}</Badge>
              <span className="text-xs text-muted-foreground">{t("unknownHint", { set: set.name })}</span>
              <Button type="button" size="xs" variant="outline" className="ml-auto" disabled={locked}
                onClick={() => onChange(toggleFeature(router, key, set, mode))}>
                {t("unknownDrop")}
              </Button>
            </div>
          ))}
        </div>
        {preciseOn && (
          <div className="space-y-1 rounded-md bg-muted p-3 text-xs" data-testid="router-precise-notes">
            <p>{t("preciseVllmVersion")}</p>
            <p>{t("preciseFilledAtSave")}</p>
            {engine !== "vllm" && (
              <p role="alert" className="flex items-start gap-1.5 text-destructive" data-testid="router-precise-needs-vllm">
                <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />{t("preciseNeedsVllm")}
              </p>
            )}
          </div>
        )}
      </FormSection>

      <FormSection title={t("eppTitle")} hint={singleEpp ? t("eppSingleHint") : undefined}>
        <Field id="router-epp-replicas" label={t("eppReplicas")}>
          <Input id="router-epp-replicas" type="number" min={1} step={1} className="w-28" disabled={singleEpp}
            value={router.epp.replicas ?? 1} onChange={(e) => setEppReplicas(e.target.value)} />
        </Field>
        <ResourceFields
          idPrefix="router-epp"
          section={router.epp}
          onChange={(next) => onChange({ ...router, epp: next })}
        />
      </FormSection>

      {showProxy && (
        <FormSection title={t("envoyTitle")} hint={t("envoyHint")}>
          <ResourceFields
            idPrefix="router-envoy"
            section={router.proxy}
            onChange={(next) => onChange({ ...router, proxy: next })}
          />
        </FormSection>
      )}

      <FormSection
        title={t("advancedTitle")}
        hint={locked ? t("advancedLockedHint") : t("advancedHint")}
        action={locked ? (
          <Button type="button" size="xs" variant="outline" data-testid="router-advanced-revert"
            onClick={() => onChange({ ...router, advanced: null })}>
            <RotateCcw className="size-3.5" />{t("advancedRevert")}
          </Button>
        ) : (
          <Button type="button" size="xs" variant="outline" disabled={render.isPending} data-testid="router-advanced-start"
            onClick={startAdvanced}>
            {render.isPending ? <Loader2 className="size-3.5 animate-spin" /> : <Wand2 className="size-3.5" />}
            {t("advancedStart")}
          </Button>
        )}
      >
        {router.advanced && (
          <div className="space-y-2">
            <Badge variant="secondary" data-testid="router-advanced-badge"><Lock />{t("advancedBadge", { set: router.advanced.feature_set })}</Badge>
            <Area
              id="router-advanced-config" aria-label={t("advancedTitle")} rows={24} nowrap value={router.advanced.epp_config}
              onChange={(v) => onChange({ ...router, advanced: { feature_set: router.advanced!.feature_set, epp_config: v } })}
            />
          </div>
        )}
      </FormSection>

      <FormSection title={t("extraTitle")} hint={t("extraHint")}>
        <Area
          id="router-extra-values" aria-label={t("extraTitle")} rows={6} nowrap value={router.extra_values ?? ""}
          placeholder={"inferenceExtension:\n  tolerations: []"}
          onChange={(v) => onChange({ ...router, extra_values: v.trim() ? v : null })}
        />
      </FormSection>

      <FormSection
        title={t("previewTitle")}
        hint={t("previewHint", { release: release.name })}
        action={
          <Button type="button" size="xs" variant="outline" disabled={render.isPending} onClick={preview} data-testid="router-preview">
            {render.isPending ? <Loader2 className="size-3.5 animate-spin" /> : <FileCode2 className="size-3.5" />}
            {rendered ? t("previewRefresh") : t("previewButton")}
          </Button>
        }
      >
        {rendered && (
          <div className="space-y-2">
            {rendered.key !== renderKey && <p role="status" className="text-xs text-amber-700 dark:text-amber-400">{t("previewStale")}</p>}
            {rendered.result.warnings.map((w) => (
              <p key={w} className="flex items-start gap-1.5 text-xs text-amber-700 dark:text-amber-400">
                <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />{w}
              </p>
            ))}
            <textarea
              readOnly rows={18} wrap="off" spellCheck={false} aria-label="values.yaml" data-testid="router-preview-values"
              className="w-full rounded-md border bg-muted px-3 py-1.5 font-mono text-xs leading-relaxed"
              value={rendered.result.values_yaml}
            />
          </div>
        )}
      </FormSection>
    </FormCard>
  );
}

function FeatureRow({ feature, router, set, mode, locked, chartVersion, errors, onChange }: {
  feature: LlmdFeature;
  router: RecipeRouter;
  set: LlmdFeatureSet;
  mode: RouterMode;
  locked: boolean;
  chartVersion: string;
  errors: { field: string; reason: string }[];
  onChange: (router: RecipeRouter) => void;
}) {
  const t = useTranslations("servingRecipes.routerTab");
  const tRoot = useTranslations();
  const enabled = feature.key in router.features;
  const mandatory = feature.mandatory_in.includes(mode);
  // toggleFeature hands back the same router when the rules refuse (needed by another feature, a conflict that cannot go).
  const refused = toggleFeature(router, feature.key, set, mode) === router;
  const disabled = locked || refused;
  const labelKey = featureLabelKey([set], feature.key);
  const id = `router-feature-${feature.key}`;
  const values = router.features[feature.key] ?? {};

  return (
    <div className="rounded-md border p-3" data-testid={id}>
      <label htmlFor={id} className="flex items-center gap-2 text-sm font-medium">
        <input id={id} type="checkbox" checked={enabled} disabled={disabled}
          onChange={() => onChange(toggleFeature(router, feature.key, set, mode))} />
        {labelKey ? tRoot(labelKey) : feature.key}
        {mandatory && <Badge variant="outline">{t("mandatoryBadge")}</Badge>}
        {feature.serving_change && <Badge variant="outline">{t("servingChangeBadge")}</Badge>}
        {locked && <Lock className="size-3.5 text-muted-foreground" aria-label={t("locked")} />}
      </label>
      {enabled && feature.fields.length > 0 && (
        <div className="mt-3 space-y-3 sm:pl-6">
          {feature.fields.map((field) => (
            <FeatureInput
              key={field.name}
              feature={feature}
              field={field}
              value={values[field.name]}
              gated={inputGatedByChart(field, chartVersion)}
              chartVersion={chartVersion}
              error={errors.find((e) => e.field === field.name)?.reason ?? null}
              onChange={(v) => onChange(setFeatureInput(router, feature.key, field.name, v))}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function FeatureInput({ feature, field, value, gated, chartVersion, error, onChange }: {
  feature: LlmdFeature;
  field: LlmdInputField;
  value: number | boolean | string | undefined;
  gated: boolean;
  chartVersion: string;
  error: string | null;
  onChange: (value: number | boolean | string | undefined) => void;
}) {
  const t = useTranslations("servingRecipes.routerTab");
  const id = `router-input-${feature.key}-${field.name}`;
  const labelKey = `fields.${feature.key}.${field.name}`;
  const label = t.has(labelKey as never) ? t(labelKey as never) : field.name;
  const { minimum, maximum } = field;
  const range = minimum !== null && maximum !== null ? t("rangeBoth", { min: minimum, max: maximum })
    : minimum !== null ? t("rangeMin", { min: minimum })
    : maximum !== null ? t("rangeMax", { max: maximum })
    : null;
  const note = gated ? t("needsChart", { version: field.min_chart_version ?? "", chart: chartVersion }) : range;
  const hasDefault = field.default !== null && field.default !== undefined;

  let control: React.ReactNode;
  if (field.kind === "bool") {
    control = (
      <input id={id} type="checkbox" disabled={gated}
        checked={typeof value === "boolean" ? value : field.default === true}
        onChange={(e) => onChange(e.target.checked)} />
    );
  } else if (field.kind === "choice") {
    control = (
      <FormSelect id={id} className="w-48" disabled={gated} value={String(value ?? field.default ?? "")} onValueChange={(v) => onChange(v)}>
        {field.choices.map((c) => {
          const choiceKey = `choices.${feature.key}.${field.name}.${c}`;
          return <FormSelectItem key={c} value={c}>{t.has(choiceKey as never) ? t(choiceKey as never) : c}</FormSelectItem>;
        })}
      </FormSelect>
    );
  } else {
    control = (
      <Input
        id={id} type="number" className="w-40" disabled={gated} aria-invalid={error ? true : undefined}
        step={field.kind === "int" ? 1 : "any"} min={field.minimum ?? undefined} max={field.maximum ?? undefined}
        placeholder={hasDefault ? String(field.default) : ""}
        value={typeof value === "number" && Number.isFinite(value) ? value : ""}
        onChange={(e) => onChange(e.target.value === "" ? undefined : Number(e.target.value))}
      />
    );
  }

  return (
    <Field id={id} label={label} required={field.required && !hasDefault}>
      {control}
      {note && <p className="text-xs leading-snug text-muted-foreground">{note}</p>}
      {error && <p role="alert" className="text-xs leading-snug text-destructive" data-testid={`${id}-error`}>{t(`error.${error}` as never)}</p>}
    </Field>
  );
}

const RESOURCE_ROWS = [
  ["requests", "cpu"], ["requests", "memory"], ["limits", "cpu"], ["limits", "memory"],
] as const;

function ResourceFields<T extends { resources?: Record<string, unknown> } & Record<string, unknown>>({ idPrefix, section, onChange }: {
  idPrefix: string;
  section: T;
  onChange: (next: T) => void;
}) {
  const t = useTranslations("servingRecipes.routerTab");
  return (
    <div className="grid gap-3">
      {RESOURCE_ROWS.map(([bucket, name]) => (
        <Field key={`${bucket}-${name}`} id={`${idPrefix}-${bucket}-${name}`} label={t(`resource.${bucket}.${name}`)}>
          <Input
            id={`${idPrefix}-${bucket}-${name}`} className="w-full max-w-40 font-mono text-xs"
            placeholder={name === "cpu" ? "500m" : "1Gi"}
            value={resourceValue(section, bucket, name)}
            onChange={(e) => onChange(setResource(section, bucket, name, e.target.value))}
          />
        </Field>
      ))}
    </div>
  );
}
