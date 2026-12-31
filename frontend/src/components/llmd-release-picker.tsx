"use client";

import { useEffect, useRef } from "react";
import { AlertTriangle } from "lucide-react";
import { useTranslations } from "next-intl";

import { useLlmdReleases } from "@/hooks/use-api";
import { isMovingTag } from "@/lib/llmd-router";
import type { LlmdImageTags, LlmdRelease } from "@/types";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

interface Props {
  value: string | null;
  onChange: (id: string | null) => void;
  /** Tag overrides keyed `epp`, `envoy`, `sidecar`; blank ones are never kept. */
  tags: Record<string, string>;
  onTagsChange: (tags: Record<string, string>) => void;
  showSidecar: boolean;
  /** Show the tag override inputs. Without it the picker only shows the release's own tags. */
  showTags?: boolean;
  /** Selected first when nothing is chosen yet, and marked with `preferredLabel`. */
  preferredReleaseId?: string | null;
  preferredLabel?: string;
  /** Pick the preferred or default release once on load while nothing is chosen. Default true. */
  autoSelectDefault?: boolean;
  /** The release and tags a deployment already runs: while that release stays selected, its stored tags show instead of the release's. */
  stored?: { releaseId: string | null; tags: LlmdImageTags | null };
  required?: boolean;
  /** Said at the field when it was left open. */
  missing?: string;
}

type TagKey = "epp" | "envoy" | "sidecar";

function releaseTag(release: LlmdRelease, key: TagKey): string | null {
  if (key === "epp") return release.epp_tag;
  if (key === "envoy") return release.envoy_repository ? release.envoy_tag : null;
  return release.sidecar_tag;
}

export function LlmdReleasePicker({
  value, onChange, tags, onTagsChange, showSidecar, showTags = false,
  preferredReleaseId, preferredLabel, autoSelectDefault = true, stored, required, missing,
}: Props) {
  const t = useTranslations("llmd.releases");
  const { data: releases, isError, error } = useLlmdReleases();
  const autoDone = useRef(false);

  useEffect(() => {
    if (autoDone.current || !releases || value !== null || !autoSelectDefault) return;
    autoDone.current = true;
    const preferred = releases.find((r) => r.id === preferredReleaseId && !r.archived);
    const pick = preferred ?? releases.find((r) => r.is_default && !r.archived);
    if (pick) onChange(pick.id);
  }, [releases, value, autoSelectDefault, preferredReleaseId, onChange]);

  if (isError) return <p role="alert" className="text-sm text-destructive">{error.message}</p>;
  if (!releases) return <div className="h-9 animate-pulse rounded-md bg-muted" aria-busy="true" />;

  const selected = releases.find((r) => r.id === value) ?? null;
  const options = releases.filter((r) => !r.archived || r.id === value);
  const keys: TagKey[] = ["epp", ...(selected?.envoy_repository ? ["envoy" as const] : []), ...(showSidecar ? ["sidecar" as const] : [])];
  const baseTag = (key: TagKey) => {
    if (!selected) return "";
    const kept = stored && stored.releaseId === selected.id ? stored.tags?.[key]?.trim() : "";
    return kept || releaseTag(selected, key) || "";
  };
  const effective = (key: TagKey) => (selected ? tags[key]?.trim() || baseTag(key) : "");
  const moving = keys.filter((k) => isMovingTag(effective(k)));

  const choose = (id: string) => {
    onChange(id || null);
    if (Object.keys(tags).length > 0) onTagsChange({});
  };
  const setTag = (key: TagKey, tag: string) => {
    const next = { ...tags, [key]: tag };
    onTagsChange(Object.fromEntries(Object.entries(next).filter(([, v]) => v.trim() !== "")));
  };
  const optionLabel = (r: LlmdRelease) =>
    [r.name, r.is_default && t("defaultBadge"), r.id === preferredReleaseId && preferredLabel, r.archived && t("archivedBadge")]
      .filter(Boolean).join(" · ");

  return (
    <div className="space-y-3">
      <div className="space-y-2">
        <Label htmlFor="llmd-release">{t("picker.label")}{required && <span aria-hidden className="text-destructive"> *</span>}</Label>
        <FormSelect id="llmd-release" required={required} aria-invalid={!!missing} value={value ?? ""} onValueChange={choose} placeholder={t("picker.placeholder")} className="w-full">
          {options.map((r) => (
            <FormSelectItem key={r.id} value={r.id} disabled={r.archived}>{optionLabel(r)}</FormSelectItem>
          ))}
        </FormSelect>
        {missing && <p role="alert" className="text-xs text-destructive">{missing}</p>}
      </div>

      {selected && (
        <div className="space-y-2 rounded-md border p-3 text-xs">
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <div>
              <div className="text-muted-foreground">{t("picker.chart")}</div>
              <div className="font-mono break-all">{selected.chart_name} {selected.chart_version}</div>
            </div>
            <div>
              <div className="text-muted-foreground">{t("picker.images")}</div>
              <div className="font-mono break-all">
                {keys.map((k) => `${k} ${effective(k)}`).join(" / ")}
              </div>
            </div>
          </div>
          {showTags && (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              {keys.map((k) => (
                <div key={k} className="space-y-1">
                  <Label htmlFor={`llmd-tag-${k}`}>{t(`picker.tag.${k}`)}</Label>
                  <Input
                    id={`llmd-tag-${k}`}
                    value={tags[k] ?? ""}
                    placeholder={baseTag(k)}
                    onChange={(e) => setTag(k, e.target.value)}
                  />
                </div>
              ))}
            </div>
          )}
          {moving.length > 0 && (
            <p role="status" className="flex items-start gap-1.5 text-amber-700 dark:text-amber-400">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
              {t("picker.movingWarning", { tags: moving.join(", ") })}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
