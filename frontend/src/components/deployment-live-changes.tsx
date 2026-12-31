"use client";

import { Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { useDiscardLiveChanges, useImportLiveChanges } from "@/hooks/use-api";
import { diffRows } from "@/lib/live-changes";
import { parseServerDate, useLocaleTag } from "@/lib/locale";
import type { LiveChangeDiff, ModelDeployment } from "@/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

/** Marks a deployment whose engine was changed in the cluster. The text is the caller's: admin and team word it alike. */
export function LiveChangedBadge({ label, className }: { label: string; className?: string }) {
  return (
    <Badge
      variant="outline"
      className={`border-amber-500/50 text-amber-700 dark:text-amber-400 ${className ?? ""}`}
      data-testid="live-changed-badge"
    >
      {label}
    </Badge>
  );
}

const VALUE = "font-mono text-xs break-all whitespace-pre-wrap";

function PoolTable({ diff }: { diff: LiveChangeDiff }) {
  const t = useTranslations("adminDeployments");
  return (
    <div className="rounded-md border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead className="w-40" />
            <TableHead>{t("liveChangesPortal")}</TableHead>
            <TableHead>{t("liveChangesCluster")}</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {diffRows(diff).map((row) => (
            <TableRow key={`${row.kind}/${row.label}`} data-kind={row.kind}>
              <TableCell className="align-top text-muted-foreground">{t(`liveChangesKind_${row.kind}`)}</TableCell>
              <TableCell className={`align-top ${VALUE}`}>{row.portal || "-"}</TableCell>
              <TableCell className={`align-top ${VALUE}`}>{row.cluster || "-"}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

/**
 * Engine values someone changed in the cluster (kubectl), against what the portal applied.
 * An admin either imports them into this deployment or replaces them with the portal's.
 */
export function LiveChangesCard({ dep }: { dep: ModelDeployment }) {
  const t = useTranslations("adminDeployments");
  const locale = useLocaleTag();
  const importChanges = useImportLiveChanges(dep.id);
  const discardChanges = useDiscardLiveChanges(dep.id);
  const found = dep.live_changes;
  if (!found) return null;

  const busy = importChanges.isPending || discardChanges.isPending;
  const failed = (e: unknown) => toast.error(e instanceof Error ? e.message : String(e));
  const pools = Object.entries(found.pools);
  const poolLabel: Record<string, string> = { prefill: t("pdPrefill"), decode: t("pdDecode") };

  function runImport() {
    if (!found || !window.confirm(t("liveChangesImportConfirm"))) return;
    importChanges.mutate(found.live_hash, { onSuccess: () => toast.success(t("liveChangesImported")), onError: failed });
  }

  function runDiscard() {
    if (!found || !window.confirm(t("liveChangesDiscardConfirm"))) return;
    discardChanges.mutate(found.live_hash, { onSuccess: () => toast.success(t("liveChangesDiscarded")), onError: failed });
  }

  return (
    <Card id="live-changes" className="scroll-mt-20 gap-4 border-amber-500/40 py-5" data-testid="live-changes">
      <CardHeader><CardTitle className="text-base">{t("liveChangesTitle")}</CardTitle></CardHeader>
      <CardContent className="space-y-3">
        <p className="text-sm text-muted-foreground">
          {t("liveChangesDetected", { time: parseServerDate(found.detected_at).toLocaleString(locale) })}
        </p>
        {found.basis === "rendered" && (
          <p className="text-xs text-muted-foreground" data-testid="live-changes-rendered-basis">{t("liveChangesRenderedBasis")}</p>
        )}
        {pools.map(([pool, diff]) => (
          <div key={pool} className="space-y-1" data-pool={pool}>
            {poolLabel[pool] && <div className="text-sm font-medium">{poolLabel[pool]}</div>}
            <PoolTable diff={diff} />
          </div>
        ))}
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={runImport} disabled={busy} data-testid="live-changes-import">
            {importChanges.isPending && <Loader2 className="size-3.5 animate-spin" />}{t("liveChangesImport")}
          </Button>
          <Button size="sm" variant="outline" onClick={runDiscard} disabled={busy} data-testid="live-changes-discard">
            {discardChanges.isPending && <Loader2 className="size-3.5 animate-spin" />}{t("liveChangesDiscard")}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}
