"use client";

import Link from "next/link";
import { useState } from "react";
import { AlertTriangle, Loader2 } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import {
  useConvertDeploymentRouter, useLlmdReleases, useRetryAggregatedRouter, useUpdateDeploymentRelease,
} from "@/hooks/use-api";
import { useWarningText } from "@/hooks/use-warning-text";
import { isValidationAttempt, otherRouters, routerFault } from "@/lib/deployment-detail";
import { cleanTags, releaseEditChanges, routerTagRows } from "@/lib/llmd-router";
import type { LinkedLlmdStack, ModelDeployment, RouterStackSummary } from "@/types";
import { ToneBadge } from "@/components/state-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { LlmdReleasePicker } from "@/components/llmd-release-picker";
import { RouterFeatureBadges } from "@/components/llmd-router-features";
import { HealthBadge, RouterMessage, SyncBadge } from "@/components/router-status";

type Action = "convert" | "edit" | null;

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="text-sm">{children}</div>
    </div>
  );
}

/** A router by name, with what Argo CD reports of it. */
function RouterName({ router }: { router: RouterStackSummary | LinkedLlmdStack }) {
  return (
    <>
      <Link href={`/admin/llmd/${router.id}`} className="font-medium text-primary underline-offset-4 hover:underline">{router.name}</Link>
      {router.health_status && <HealthBadge status={router.health_status} />}
      {router.sync_status && <SyncBadge status={router.sync_status} />}
    </>
  );
}

/**
 * The ways requests reach the deployment's pods: through its own address, with the llm-d router
 * that stands there or the button that puts one there, and through routers of others that select
 * the same pods. It reads only the release list (database); the cluster is touched by the buttons alone.
 */
export function DeploymentRouterCard({ dep }: { dep: ModelDeployment }) {
  const t = useTranslations("llmd.deploy");
  const common = useTranslations("common");
  const releases = useLlmdReleases();
  const retry = useRetryAggregatedRouter(dep.id);
  const [action, setAction] = useState<Action>(null);

  const pd = dep.serving_mode === "pd";
  const locked = isValidationAttempt(dep);
  const release = releases.data?.find((r) => r.id === dep.llmd_release_id) ?? null;
  const routed = dep.llmd_release_id !== null;
  const own = dep.router_stack;
  const fault = routerFault(dep);
  const others = otherRouters(dep);
  const rows = routed ? routerTagRows(dep.llmd_image_tags, release, pd) : [];
  const address = (pd && own?.ingress_host) || dep.ingress_host;
  // A finished validation attempt has nothing left in the cluster: only the release it ran with is worth telling.
  const gone = dep.validation_state === "retired";
  if (gone && !routed) return null;

  return (
    <Card id="router" className="scroll-mt-20 gap-4 py-5" data-testid="deployment-router-card">
      <CardHeader><CardTitle className="text-base">{t("cardTitle")}</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <div className="space-y-3 rounded-md border p-3">
          {!gone && <div className="text-xs text-muted-foreground">{t("ownAddress")}</div>}
          {!gone && <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
            <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm" data-testid="router-path">
              {pd && !own ? t("none") : (
                <>
                  <span className="break-all font-mono">{address}</span>
                  <span>→</span>
                  {own && !dep.router_cutover_pending ? <RouterName router={own} />
                    : <span>{t(routed && !dep.router_cutover_pending ? "router" : "service")}</span>}
                  <span>→ {t("pods")}</span>
                </>
              )}
            </div>
            {!routed && !pd && (
              <Button size="sm" variant="outline" disabled={locked} onClick={() => setAction("convert")} data-testid="router-convert-button">
                {t("convert")}
              </Button>
            )}
            {routed && (
              <Button size="sm" variant="outline" disabled={locked} onClick={() => setAction("edit")} data-testid="router-edit-button">
                {t("editRelease")}
              </Button>
            )}
          </div>}
          {!routed && !pd && !locked && <p className="text-xs text-muted-foreground" data-testid="router-none">{t("noneHint")}</p>}
          {dep.router_cutover_pending && (
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <ToneBadge tone="busy" data-testid="router-cutover-badge">{t("cutoverBadge")}</ToneBadge>
              {own && <RouterName router={own} />}
              {!dep.router_apply_error && <span className="text-xs text-muted-foreground" data-testid="router-cutover-hint">{t("cutoverHint")}</span>}
            </div>
          )}
          {fault && (
            <div role="status" className="flex flex-wrap items-center gap-3 text-sm" data-testid="router-apply-error">
              <AlertTriangle className="size-4 shrink-0 text-amber-500" />
              <span className="min-w-0 flex-1 whitespace-pre-wrap [overflow-wrap:anywhere]">{fault}</span>
              {!pd && routed && (
                <Button variant="outline" size="sm" disabled={retry.isPending || locked}
                  onClick={() => retry.mutate(undefined, { onError: (e) => toast.error(e.message) })}>{common("retry")}</Button>
              )}
            </div>
          )}
          {routed && (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <Row label={t("release")}>
                <span data-testid="router-release-name">{release?.name ?? t("releaseUnknown")}</span>
                {release?.archived && <Badge variant="secondary" className="ml-2">{t("archived")}</Badge>}
              </Row>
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
          {pd && own && <p className="text-xs text-muted-foreground">{t(own.created_by_deployment ? "createdTogether" : "linked")}</p>}
        </div>
        {others.length > 0 && (
          <div className="space-y-3 rounded-md border p-3" data-testid="router-others">
            <div className="text-xs text-muted-foreground">{t("otherRouters")}</div>
            {others.map((stack) => (
              <div key={stack.id} className="space-y-1">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <RouterName router={stack} />
                  {stack.namespace && <span className="font-mono text-xs text-muted-foreground">{stack.namespace}</span>}
                  <span>→ {t("pods")}</span>
                  <code className="break-all text-xs text-muted-foreground sm:ml-auto">
                    {Object.entries(stack.selector).map(([k, v]) => `${k}=${v}`).join(",")}
                  </code>
                </div>
                {stack.status_message && (
                  <RouterMessage health={stack.health_status} sync={stack.sync_status} className="whitespace-pre-wrap text-xs">{stack.status_message}</RouterMessage>
                )}
              </div>
            ))}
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
  const changes = releaseEditChanges(dep, releaseId, tags);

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
        <LlmdReleasePicker
          value={releaseId} onChange={setReleaseId} tags={tags} onTagsChange={setTags}
          showSidecar={dep.serving_mode === "pd"} showTags autoSelectDefault={false}
          stored={{ releaseId: dep.llmd_release_id, tags: dep.llmd_image_tags }}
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
