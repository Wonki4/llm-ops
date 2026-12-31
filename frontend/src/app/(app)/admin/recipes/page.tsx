"use client";

import { Suspense, useMemo, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Plus } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { useServingRecipes, useDeleteServingRecipe } from "@/hooks/use-api";
import type { ServingRecipe } from "@/types";
import { groupRecipes } from "@/lib/recipe-groups";
import { shortImage } from "@/lib/short-text";
import { RecipeModelNavigation } from "@/components/recipe-model-navigation";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { DeployFromRecipeDialog } from "@/components/deploy-from-recipe-dialog";
import { RecipeRepositoryIcon } from "@/components/recipe-repository-icon";
import { RecipeValidatedBadge } from "@/components/recipe-validated-badge";

export default function AdminRecipesPage() {
  return <Suspense fallback={<div className="h-32 animate-pulse rounded-lg bg-muted" />}><RecipeLibrary /></Suspense>;
}

function RecipeLibrary() {
  const t = useTranslations("servingRecipes");
  const tv = useTranslations("recipeValidation");
  const [validationIds, setValidationIds] = useState<Set<string>>(new Set());
  const query = useServingRecipes();
  const owners = useMemo(() => groupRecipes(query.data ?? []), [query.data]);
  const requested = useSearchParams().get("repo");
  const selectedOwner = owners.find(owner => owner.models.some(m => m.repo === requested)) ?? owners[0];
  const selectedModel = selectedOwner?.models.find(m => m.repo === requested) ?? selectedOwner?.models[0];
  const deleteMut = useDeleteServingRecipe();
  const [deployTarget, setDeployTarget] = useState<ServingRecipe | null>(null);

  function selectModel(repo: string) {
    const url = new URL(window.location.href);
    url.searchParams.set("repo", repo);
    window.history.replaceState(null, "", url);
  }

  function remove(r: ServingRecipe) {
    if (!confirm(t("deleteConfirm", { name: r.name }))) return;
    deleteMut.mutate(r.id, { onError: (e) => toast.error(e instanceof Error ? e.message : t("saveError")) });
  }

  return <div className="space-y-6">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 className="text-2xl font-bold">{t("title")}</h1>
        <p className="mt-1 text-muted-foreground">{t("subtitle")}</p>
      </div>
      <Button asChild><Link href="/admin/recipes/new"><Plus />{t("newRecipe")}</Link></Button>
    </header>
    {validationIds.size > 0 && <div className="flex items-center justify-between rounded-md border bg-muted/20 p-3"><span className="text-sm">{tv("selectedCount", { count: validationIds.size })}</span><Button asChild><Link href={`/admin/benchmarks/validations/new?recipes=${[...validationIds].join(",")}`}>{tv("validateSelected")}</Link></Button></div>}
    {query.isPending ? <div className="h-32 animate-pulse rounded-lg bg-muted" />
      : query.isError ? <p role="alert" className="text-destructive">{query.error.message}</p>
      : !selectedModel ? <p className="rounded-lg border border-dashed p-8 text-center text-muted-foreground">{t("empty")}</p>
      : <div className="grid items-start gap-4 lg:grid-cols-[minmax(13rem,17rem)_minmax(0,1fr)]">
        <RecipeModelNavigation owners={owners} selectedRepo={selectedModel.repo} onSelect={selectModel} />
        <section className="min-w-0 overflow-hidden rounded-lg border bg-card">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
            <div className="flex min-w-0 items-center gap-3">
              <div className="flex size-12 shrink-0 items-center justify-center rounded-xl border bg-background">
                <RecipeRepositoryIcon owner={selectedOwner.owner} size={32} />
              </div>
              <div className="min-w-0">
                {selectedModel.repo && <p className="break-all text-xs text-muted-foreground">{selectedOwner.owner}</p>}
                <h2 className="flex flex-wrap items-baseline gap-x-2 font-semibold">
                  <span className="break-all">{selectedModel.model || t("unassignedModel")}</span>
                  <span className="text-sm font-normal text-muted-foreground">{t("recipeCount", {count: selectedModel.recipes.length})}</span>
                </h2>
              </div>
            </div>
            {selectedModel.repo && <Button asChild size="sm" variant="outline">
              <Link href={`/admin/recipes/new?repo=${encodeURIComponent(selectedModel.repo)}`}><Plus />{t("addForModel")}</Link>
            </Button>}
          </div>
          <Table>
            <TableHeader><TableRow>
              <TableHead className="w-10"><span className="sr-only">{tv("choose")}</span></TableHead><TableHead>{t("recipeName")}</TableHead>
              <TableHead>{t("colGpu")}</TableHead><TableHead className="text-right">{t("colActions")}</TableHead>
            </TableRow></TableHeader>
            <TableBody>{selectedModel.recipes.map(r => <TableRow key={r.id}>
              <TableCell><input type="checkbox" aria-label={`${tv("choose")}: ${r.name}`} checked={validationIds.has(r.id)} onChange={() => setValidationIds(old => { const next = new Set(old); if (next.has(r.id)) next.delete(r.id); else next.add(r.id); return next; })} /></TableCell>
              <TableCell className="min-w-44 whitespace-normal">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1 font-medium">
                  <Link href={`/admin/recipes/${r.id}`} className="wrap-anywhere hover:underline">{r.name}</Link>
                  <RecipeValidatedBadge mark={r.validation} />
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-1.5">
                  <Badge variant="secondary" className="font-mono text-[10px] uppercase">{r.engine}</Badge>
                  {r.serving_mode === "pd" && <Badge variant="outline" className="text-[10px]">P/D</Badge>}
                  <span className="font-mono text-xs text-muted-foreground wrap-anywhere" title={r.image} data-testid="recipe-image-name">{shortImage(r.image)}</span>
                </div>
              </TableCell>
              <TableCell className="whitespace-normal" title={r.gpu_resource_key}>{r.gpu_count}&nbsp;×&nbsp;{r.gpu_type ?? r.gpu_resource_key}</TableCell>
              <TableCell className="text-right whitespace-nowrap space-x-2">
                <Button asChild size="xs" variant="outline"><Link href={`/admin/recipes/${r.id}`}>{t("openKv")}</Link></Button>
                <Button size="xs" onClick={() => setDeployTarget(r)}>{t("deploy")}</Button>
                <Button asChild size="xs" variant="outline"><Link href={`/admin/recipes/${r.id}?tab=edit`}>{t("edit")}</Link></Button>
                <Button size="xs" variant="destructive" onClick={() => remove(r)}>{t("delete")}</Button>
              </TableCell>
            </TableRow>)}</TableBody>
          </Table>
        </section>
      </div>}
    <DeployFromRecipeDialog recipe={deployTarget} onClose={() => setDeployTarget(null)} />
  </div>;
}
