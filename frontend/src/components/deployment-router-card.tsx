"use client";

import { useState } from "react";
import { AlertTriangle, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import {
  useConvertDeploymentRouter, useLlmdReleases, useRetryAggregatedRouter, useUpdateDeploymentRelease,
} from "@/hooks/use-api";
import { useWarningText } from "@/hooks/use-warning-text";
import { cleanTags, releaseEditChanges, routerTagRows } from "@/lib/llmd-router";
import type { ModelDeployment } from "@/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { LlmdReleasePicker } from "@/components/llmd-release-picker";
import { RouterFeatureBadges } from "@/components/llmd-router-features";

type Action = "convert" | "edit" | null;

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="text-sm">{children}</div>
    </div>
  );
}

/**
 * The deployment's llm-d router: release, tags and features, the conversion button for a single-pool
 * deployment without llm-d, and the release edit. It reads only the release list (database); the
 * cluster is touched by the buttons alone.
 */
export function DeploymentRouterCard({ dep }: { dep: ModelDeployment }) {
  const t = useTranslations("llmd.deploy");
  const common = useTranslations("common");
  const releases = useLlmdReleases();
  const retry = useRetryAggregatedRouter(dep.id);
  const [action, setAction] = useState<Action>(null);

  const pd = dep.serving_mode === "pd";
  const locked = ["candidate", "retired"].includes(dep.validation_state ?? "");
  const release = releases.data?.find((r) => r.id === dep.llmd_release_id) ?? null;
  const routed = dep.llmd_release_id !== null;
  const applyError = dep.router_apply_error || (routed && !pd ? dep.router_stack?.status_message : null);
  const rows = routed ? routerTagRows(dep.llmd_image_tags, release, pd) : [];

  return (
    <Card data-testid="deployment-router-card">
      <CardHeader className="flex flex-row flex-wrap items-center gap-2 space-y-0">
        <CardTitle className="text-base">{t("cardTitle")}</CardTitle>
        {routed && <Badge variant="outline" data-testid="router-release-name">{release?.name ?? t("releaseUnknown")}</Badge>}
        {release?.archived && <Badge variant="secondary">{t("archived")}</Badge>}
        {dep.router_cutover_pending && <Badge data-testid="router-cutover-badge">{t("cutoverBadge")}</Badge>}
        <div className="ml-auto flex gap-2">
          {!routed && !pd && (
            <Button size="sm" variant="outline" disabled={locked} onClick={() => setAction("convert")} data-testid="router-convert-button">
              {t("convert")}
            </Button>
          )}
          {(routed || !pd) && (
            <Button size="sm" variant="outline" disabled={locked} onClick={() => setAction("edit")} data-testid="router-edit-button">
              {t("editRelease")}
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {!routed ? (
          <div className="space-y-2">
            <p className="text-sm font-medium" data-testid="router-none">{t("none")}</p>
            {!pd && <p className="text-xs text-muted-foreground">{t("noneHint")}</p>}
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <Row label={t("tags")}>
              <div className="flex flex-wrap gap-x-3 gap-y-1 font-mono text-xs" data-testid="router-tags">
                {rows.length === 0 && "-"}
                {rows.map((r) => (
                  <span key={r.key} className={r.moving ? "text-amber-600 dark:text-amber-400" : undefined}>
                    {r.key} {r.tag}{r.moving && ` (${t("movingTag")})`}
                  </span>
                ))}
              </div>
            </Row>
            <Row label={t("features")}><RouterFeatureBadges router={dep.router} /></Row>
          </div>
        )}
        {dep.router_cutover_pending && (
          <p className="text-xs text-muted-foreground" data-testid="router-cutover-hint">{t("cutoverHint")}</p>
        )}
        {applyError && (
          <div role="status" className="flex flex-wrap items-center gap-3 text-sm" data-testid="router-apply-error">
            <AlertTriangle className="size-4 shrink-0 text-amber-500" />
            <span>{applyError}</span>
            {!pd && routed && (
              <Button variant="outline" size="sm" disabled={retry.isPending || locked}
                onClick={() => retry.mutate(undefined, { onError: (e) => toast.error(e.message) })}>{common("retry")}</Button>
            )}
          </div>
        )}
      </CardContent>
      {action === "convert" && <ConvertDialog dep={dep} onClose={() => setAction(null)} />}
      {action === "edit" && <EditReleaseDialog dep={dep} onClose={() => setAction(null)} />}
    </Card>
  );
}

function ConvertDialog({ dep, onClose }: { dep: ModelDeployment; onClose: () => void }) {
  const t = useTranslations("llmd.deploy");
  const common = useTranslations("common");
  const convert = useConvertDeploymentRouter(dep.id);
  const [releaseId, setReleaseId] = useState<string | null>(null);
  const [tags, setTags] = useState<Record<string, string>>({});

  function submit() {
    if (!releaseId) return;
    convert.mutate(
      { llmd_release_id: releaseId, llmd_image_tags: cleanTags(tags) },
      {
        onSuccess: () => { toast.success(t("converted")); onClose(); },
        onError: (e) => toast.error(e.message),
      },
    );
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !convert.isPending) onClose(); }}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t("convertTitle")}</DialogTitle>
          <DialogDescription>{t("convertDesc", { name: dep.model_name })}</DialogDescription>
        </DialogHeader>
        <LlmdReleasePicker value={releaseId} onChange={setReleaseId} tags={tags} onTagsChange={setTags} showSidecar={false} showTags />
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={convert.isPending}>{common("cancel")}</Button>
          <Button onClick={submit} disabled={!releaseId || convert.isPending} data-testid="router-convert-confirm">
            {convert.isPending && <Loader2 className="size-3.5 animate-spin" />}{t("convertConfirm")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function EditReleaseDialog({ dep, onClose }: { dep: ModelDeployment; onClose: () => void }) {
  const t = useTranslations("llmd.deploy");
  const common = useTranslations("common");
  const update = useUpdateDeploymentRelease(dep.id);
  const warningText = useWarningText();
  const [releaseId, setReleaseId] = useState<string | null>(dep.llmd_release_id);
  const [tags, setTags] = useState<Record<string, string>>({});
  // A single-pool deployment without llm-d moves to it on any edit save, so saving is allowed unchanged.
  const legacy = dep.llmd_release_id === null;
  const changes = releaseEditChanges(dep, releaseId, tags) ?? (legacy ? {} : null);

  function submit() {
    if (!changes) return;
    update.mutate(changes, {
      onSuccess: (res) => {
        toast.success(t("saved"));
        (res.warnings ?? []).forEach((w) => toast.warning(warningText(w)));
        onClose();
      },
      onError: (e) => toast.error(e.message),
    });
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !update.isPending) onClose(); }}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t("editTitle")}</DialogTitle>
          <DialogDescription>{t("editDesc")}</DialogDescription>
        </DialogHeader>
        {legacy && <p className="rounded-md border bg-muted/30 px-3 py-2 text-xs text-muted-foreground" data-testid="router-edit-legacy-note">{t("editLegacyNote")}</p>}
        <LlmdReleasePicker
          value={releaseId} onChange={setReleaseId} tags={tags} onTagsChange={setTags}
          showSidecar={dep.serving_mode === "pd"} showTags autoSelectDefault={false}
        />
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={update.isPending}>{common("cancel")}</Button>
          <Button onClick={submit} disabled={!changes || update.isPending} data-testid="router-edit-save">
            {update.isPending && <Loader2 className="size-3.5 animate-spin" />}{common("save")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
