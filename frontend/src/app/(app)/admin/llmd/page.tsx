"use client";

import { Suspense } from "react";
import Link from "next/link";
import { Loader2, Plus, Trash2, Network, ChevronRight } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { useLlmdStacks, useDeleteLlmdStack, useK8sClusterSettings, useLlmdReleases, useLlmdFeatureSets } from "@/hooks/use-api";
import type { LlmdStackSummary } from "@/types";
import { HealthBadge, RouterMessage, SyncBadge } from "@/components/router-status";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ServingDeployTabs } from "@/components/serving-deploy-tabs";
import { Card, CardContent } from "@/components/ui/card";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { LlmdReleasesTab } from "@/components/llmd-releases-tab";
import { ServingScopeFilter, useClusterName, useServingScope } from "@/components/serving-scope-filter";
import { inScope } from "@/lib/serving-scope";
import { featureLabelKey } from "@/lib/llmd-router";

export default function LlmdPage() {
  // useSearchParams (the scope filter) needs a Suspense boundary for static prerendering.
  return (
    <Suspense fallback={<div className="h-64 animate-pulse rounded-lg bg-muted" />}>
      <LlmdStacks />
    </Suspense>
  );
}

function LlmdStacks() {
  const t = useTranslations("llmd");
  const tr = useTranslations("llmd.releases");
  const ts = useTranslations("serving");
  const tAll = useTranslations();
  const { data: releases } = useLlmdReleases();
  const { data: featureSets } = useLlmdFeatureSets();
  const featureLabel = (key: string) => {
    const labelKey = featureLabelKey(featureSets, key);
    return labelKey && tAll.has(labelKey) ? tAll(labelKey) : key;
  };
  const releaseName = (id: string | null) => (id ? releases?.find((r) => r.id === id)?.name : undefined);
  const { data: allStacks, isLoading } = useLlmdStacks();
  const settings = useK8sClusterSettings();
  const [scope, setScope] = useServingScope(settings.data);
  const clusterName = useClusterName();
  const stacks = allStacks?.filter((s) => inScope(scope, s));
  const deleteMut = useDeleteLlmdStack();

  if (!settings.data) {
    return settings.isError ? <p role="alert">{settings.error.message}</p>
      : <div className="h-64 animate-pulse rounded-lg bg-muted" aria-busy="true" />;
  }

  const handleDelete = (e: React.MouseEvent, s: LlmdStackSummary) => {
    e.preventDefault();
    e.stopPropagation();
    if (!window.confirm(t("deleteConfirm", { name: s.name }))) return;
    deleteMut.mutate(s.id, {
      onSuccess: () => toast.success(t("deleteSuccess")),
      onError: (err) => toast.error(err instanceof Error ? err.message : t("deleteFailed")),
    });
  };

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold flex items-center gap-2"><Network className="size-5" />{t("title")}</h1>
          <p className="text-muted-foreground mt-1">{t("description")}</p>
        </div>
        <Button asChild size="sm">
          <Link href="/admin/llmd/new"><Plus className="size-4" />{t("addButton")}</Link>
        </Button>
      </div>

      <Tabs defaultValue="stacks">
        <TabsList>
          <TabsTrigger value="stacks">{tr("tabStacks")}</TabsTrigger>
          <TabsTrigger value="releases">{tr("tabReleases")}</TabsTrigger>
        </TabsList>
        <TabsContent value="stacks" className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <ServingDeployTabs scope={scope} />
        <ServingScopeFilter scope={scope} onChange={setScope} items={allStacks ?? []} settings={settings.data} />
      </div>

      <Card>
        <CardContent className="pt-6">
        {isLoading ? (
          <div className="flex justify-center py-8"><Loader2 className="size-5 animate-spin text-muted-foreground" /></div>
        ) : stacks && stacks.length > 0 ? (
          <div className="space-y-2">
            {stacks.map((s) => (
              <Link
                key={s.id}
                href={`/admin/llmd/${s.id}`}
                className="flex items-center justify-between gap-3 rounded-md border p-3 transition-colors hover:border-primary hover:bg-muted/40"
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-medium truncate">{s.name}</span>
                    <SyncBadge label={t("syncLabel")} status={s.sync_status} />
                    <HealthBadge label={t("healthLabel")} status={s.health_status} />
                  </div>
                  <div className="text-xs text-muted-foreground mt-0.5 space-x-2 font-mono">
                    <span>→ {s.target_model_name}</span><span>{clusterName(s.cluster_id)} / {s.namespace}</span>
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                    <span>{tr("release")}: {releaseName(s.llmd_release_id) ?? tr("none")}</span>
                    {s.features.map((f) => (
                      <Badge key={f} variant="outline">{featureLabel(f)}</Badge>
                    ))}
                  </div>
                  {s.status_message && <RouterMessage health={s.health_status} sync={s.sync_status} className="mt-1 text-xs">{s.status_message}</RouterMessage>}
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  <Button
                    variant="ghost"
                    size="icon-xs"
                    className="text-destructive hover:text-destructive"
                    onClick={(e) => handleDelete(e, s)}
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                  <ChevronRight className="size-4 text-muted-foreground" />
                </div>
              </Link>
            ))}
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">{allStacks?.length ? ts("scopeEmpty") : t("empty")}</p>
        )}
      </CardContent>
    </Card>
        </TabsContent>
        <TabsContent value="releases">
          <LlmdReleasesTab />
        </TabsContent>
      </Tabs>
    </div>
  );
}
