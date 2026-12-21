"use client";

import { useState } from "react";
import { AlertTriangle, Archive, ArchiveRestore, Loader2, Pencil, Plus, Star } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import {
  useArchiveLlmdRelease,
  useCreateLlmdRelease,
  useLlmdFeatureSets,
  useLlmdReleases,
  useSetDefaultLlmdRelease,
  useUpdateLlmdRelease,
} from "@/hooks/use-api";
import type { LlmdRelease, LlmdReleaseInput } from "@/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

interface Draft {
  id: string | null;
  usedBy: number;
  name: string;
  description: string;
  feature_set: string;
  chart_repo: string; chart_name: string; chart_version: string;
  epp_registry: string; epp_repository: string; epp_tag: string;
  envoy_repository: string; envoy_tag: string;
  sidecar_repository: string; sidecar_tag: string;
  sidecar_args: string;
}

const EMPTY: Draft = {
  id: null, usedBy: 0, name: "", description: "", feature_set: "",
  chart_repo: "", chart_name: "", chart_version: "",
  epp_registry: "", epp_repository: "", epp_tag: "",
  envoy_repository: "", envoy_tag: "",
  sidecar_repository: "", sidecar_tag: "", sidecar_args: "",
};

function draftOf(r: LlmdRelease): Draft {
  return {
    id: r.id, usedBy: r.used_by, name: r.name, description: r.description ?? "", feature_set: r.feature_set,
    chart_repo: r.chart_repo, chart_name: r.chart_name, chart_version: r.chart_version,
    epp_registry: r.epp_registry, epp_repository: r.epp_repository, epp_tag: r.epp_tag,
    envoy_repository: r.envoy_repository ?? "", envoy_tag: r.envoy_tag ?? "",
    sidecar_repository: r.sidecar_repository, sidecar_tag: r.sidecar_tag, sidecar_args: r.sidecar_args.join("\n"),
  };
}

function inputOf(d: Draft): LlmdReleaseInput {
  const args = d.sidecar_args.split("\n").map((a) => a.trim()).filter(Boolean);
  return {
    name: d.name.trim(),
    description: d.description.trim() || null,
    feature_set: d.feature_set,
    chart_repo: d.chart_repo.trim(), chart_name: d.chart_name.trim(), chart_version: d.chart_version.trim(),
    epp_registry: d.epp_registry.trim(), epp_repository: d.epp_repository.trim(), epp_tag: d.epp_tag.trim(),
    envoy_repository: d.envoy_repository.trim() || null,
    envoy_tag: d.envoy_tag.trim() || null,
    sidecar_repository: d.sidecar_repository.trim(), sidecar_tag: d.sidecar_tag.trim(),
    // Blank on a new release: the server fills the feature set's default arguments.
    sidecar_args: args.length > 0 ? args : null,
  };
}

export function LlmdReleasesTab() {
  const t = useTranslations("llmd.releases");
  const { data: releases, isLoading } = useLlmdReleases();
  const { data: featureSets } = useLlmdFeatureSets();
  const createMut = useCreateLlmdRelease();
  const updateMut = useUpdateLlmdRelease();
  const defaultMut = useSetDefaultLlmdRelease();
  const archiveMut = useArchiveLlmdRelease();
  const [draft, setDraft] = useState<Draft | null>(null);

  const fail = (e: unknown) => toast.error(e instanceof Error ? e.message : t("saveFailed"));

  const save = (e: React.FormEvent) => {
    e.preventDefault();
    if (!draft) return;
    const done = { onSuccess: () => { toast.success(t("saved")); setDraft(null); }, onError: fail };
    if (draft.id) updateMut.mutate({ id: draft.id, body: inputOf(draft) }, done);
    else createMut.mutate(inputOf(draft), done);
  };
  const setDefault = (r: LlmdRelease) =>
    defaultMut.mutate(r.id, { onSuccess: () => toast.success(t("defaultSet", { name: r.name })), onError: fail });
  const toggleArchive = (r: LlmdRelease) =>
    archiveMut.mutate(
      { id: r.id, archived: !r.archived },
      { onSuccess: () => toast.success(t(r.archived ? "unarchived" : "archived")), onError: fail },
    );

  const set = (patch: Partial<Draft>) => setDraft((d) => (d ? { ...d, ...patch } : d));
  const locked = !!draft && draft.id !== null && draft.usedBy > 0;
  const field = (id: string, label: string, key: keyof Draft, opts: { lockable?: boolean; required?: boolean } = {}) => (
    <div className="space-y-1">
      <Label htmlFor={`rel-${id}`}>{label}</Label>
      <Input
        id={`rel-${id}`}
        value={String(draft?.[key] ?? "")}
        required={opts.required}
        disabled={opts.lockable && locked}
        onChange={(e) => set({ [key]: e.target.value } as Partial<Draft>)}
      />
    </div>
  );
  const tagsOf = (r: LlmdRelease) =>
    [`EPP ${r.epp_tag}`, r.envoy_repository && `Envoy ${r.envoy_tag ?? ""}`, `${t("sidecar")} ${r.sidecar_tag}`].filter(Boolean).join(" / ");

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-4">
        <p className="text-sm text-muted-foreground">{t("description")}</p>
        <Button size="sm" onClick={() => setDraft({ ...EMPTY, feature_set: featureSets?.[featureSets.length - 1]?.name ?? "" })}>
          <Plus className="size-4" />{t("add")}
        </Button>
      </div>

      <Card>
        <CardContent className="pt-6">
          {isLoading ? (
            <div className="flex justify-center py-8"><Loader2 className="size-5 animate-spin text-muted-foreground" /></div>
          ) : releases && releases.length > 0 ? (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("name")}</TableHead>
                  <TableHead>{t("featureSet")}</TableHead>
                  <TableHead>{t("chartVersion")}</TableHead>
                  <TableHead>{t("imageTags")}</TableHead>
                  <TableHead>{t("usedBy")}</TableHead>
                  <TableHead className="text-right">{t("actions")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {releases.map((r) => (
                  <TableRow key={r.id} className={r.archived ? "opacity-60" : undefined}>
                    <TableCell>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-medium">{r.name}</span>
                        {r.is_default && <Badge>{t("defaultBadge")}</Badge>}
                        {r.archived && <Badge variant="secondary">{t("archivedBadge")}</Badge>}
                      </div>
                      {r.warnings.length > 0 && (
                        <p className="mt-1 flex items-start gap-1 text-xs text-amber-600 dark:text-amber-400">
                          <AlertTriangle className="mt-0.5 size-3 shrink-0" />
                          {t("movingWarning", { tags: r.warnings.join(", ") })}
                        </p>
                      )}
                    </TableCell>
                    <TableCell className="font-mono text-xs">{r.feature_set}</TableCell>
                    <TableCell className="font-mono text-xs">{r.chart_version}</TableCell>
                    <TableCell className="font-mono text-xs">{tagsOf(r)}</TableCell>
                    <TableCell>{r.used_by}</TableCell>
                    <TableCell>
                      <div className="flex justify-end gap-1">
                        <Button variant="ghost" size="icon-xs" aria-label={t("edit")} onClick={() => setDraft(draftOf(r))}>
                          <Pencil className="size-3.5" />
                        </Button>
                        <Button
                          variant="ghost" size="icon-xs" aria-label={t("setDefault")} title={t("setDefault")}
                          disabled={r.is_default || r.archived || defaultMut.isPending}
                          onClick={() => setDefault(r)}
                        >
                          <Star className="size-3.5" />
                        </Button>
                        <Button
                          variant="ghost" size="icon-xs"
                          aria-label={r.archived ? t("unarchive") : t("archive")}
                          title={r.is_default ? t("archiveDefaultBlocked") : r.archived ? t("unarchive") : t("archive")}
                          disabled={r.is_default || archiveMut.isPending}
                          onClick={() => toggleArchive(r)}
                        >
                          {r.archived ? <ArchiveRestore className="size-3.5" /> : <Archive className="size-3.5" />}
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          ) : (
            <p className="text-sm text-muted-foreground">{t("empty")}</p>
          )}
        </CardContent>
      </Card>

      <Dialog open={!!draft} onOpenChange={(open) => { if (!open) setDraft(null); }}>
        <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>{draft?.id ? t("editTitle") : t("addTitle")}</DialogTitle>
            <DialogDescription>{t("dialogHint")}</DialogDescription>
          </DialogHeader>
          {draft && (
            <form className="space-y-4" onSubmit={save}>
              {locked && <p role="status" className="text-xs text-muted-foreground">{t("lockedHint", { count: draft.usedBy })}</p>}
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {field("name", t("name"), "name", { required: true })}
                {field("description", t("descriptionLabel"), "description")}
                <div className="space-y-1">
                  <Label htmlFor="rel-feature-set">{t("featureSet")}</Label>
                  <FormSelect
                    id="rel-feature-set" className="w-full" value={draft.feature_set} disabled={locked}
                    onValueChange={(v) => set({ feature_set: v })}
                  >
                    {(featureSets ?? []).map((s) => <FormSelectItem key={s.name} value={s.name}>{s.name}</FormSelectItem>)}
                  </FormSelect>
                </div>
              </div>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                {field("chart-repo", t("chartRepo"), "chart_repo", { lockable: true, required: true })}
                {field("chart-name", t("chartName"), "chart_name", { lockable: true, required: true })}
                {field("chart-version", t("chartVersion"), "chart_version", { lockable: true, required: true })}
                {field("epp-registry", t("eppRegistry"), "epp_registry", { lockable: true, required: true })}
                {field("epp-repository", t("eppRepository"), "epp_repository", { lockable: true, required: true })}
                {field("epp-tag", t("eppTag"), "epp_tag", { lockable: true, required: true })}
                {field("envoy-repository", t("envoyRepository"), "envoy_repository", { lockable: true })}
                {field("envoy-tag", t("envoyTag"), "envoy_tag", { lockable: true })}
                <div className="hidden sm:block" />
                {field("sidecar-repository", t("sidecarRepository"), "sidecar_repository", { lockable: true, required: true })}
                {field("sidecar-tag", t("sidecarTag"), "sidecar_tag", { lockable: true, required: true })}
              </div>
              <p className="text-xs text-muted-foreground">{t("envoyHint")}</p>
              <div className="space-y-1">
                <Label htmlFor="rel-sidecar-args">{t("sidecarArgs")}</Label>
                <textarea
                  id="rel-sidecar-args" value={draft.sidecar_args} disabled={locked} spellCheck={false}
                  onChange={(e) => set({ sidecar_args: e.target.value })}
                  className="w-full min-h-24 rounded-md border border-input bg-transparent px-3 py-2 font-mono text-xs disabled:opacity-50"
                />
                <p className="text-xs text-muted-foreground">{t("sidecarArgsHint")}</p>
              </div>
              <div className="flex justify-end gap-2">
                <Button type="button" variant="outline" onClick={() => setDraft(null)}>{t("cancel")}</Button>
                <Button type="submit" disabled={createMut.isPending || updateMut.isPending}>
                  {(createMut.isPending || updateMut.isPending) && <Loader2 className="size-4 animate-spin" />}
                  {t("save")}
                </Button>
              </div>
            </form>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
