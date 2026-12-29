"use client";

import { Suspense, useState } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { Layers, Lock, Pencil, Trash2 } from "lucide-react";
import { toast } from "sonner";

import { GroupModelsDialog } from "@/components/access-group-dialogs";
import { AccessGroupList } from "@/components/access-group-list";
import { AccessGroupUsers } from "@/components/access-group-users";
import { AdminPage } from "@/components/admin-page";
import { AdminTeamList } from "@/components/admin-team-list";
import { PageTabs, usePageTab } from "@/components/page-tabs";
import { SubjectLimits } from "@/components/subject-limits";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useAccessGroups, useDeleteAccessGroup } from "@/hooks/use-api";
import type { AccessGroup, AccessGroupCatalogModel } from "@/types";

const TABS = ["models", "teams", "users", "limits"];

/**
 * Model access groups: pick a group on the left; the right shows its models, the teams and
 * users it is assigned to, and the budgets and limits of each person in it.
 */
function AccessGroupsPage() {
  const t = useTranslations("accessGroups");
  const { data, isLoading } = useAccessGroups();
  const params = useSearchParams();
  const router = useRouter();
  const selected = params.get("group");
  function setSelected(name: string | null) {
    const q = new URLSearchParams(params.toString());
    if (name) q.set("group", name);
    else q.delete("group");
    q.delete("teams_page");
    router.push(`?${q}`, { scroll: false });
  }
  const [creating, setCreating] = useState(false);
  const groups = data?.groups ?? [];
  const current = groups.find((g) => g.name === selected) ?? groups[0] ?? null;

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold">
          <Layers className="size-5" />
          {t("pageTitle")}
        </h1>
        <p className="mt-1 text-muted-foreground">{t("pageDescription")}</p>
      </div>

      <div className="grid gap-4 lg:grid-cols-[280px_1fr]">
        <AccessGroupList groups={groups} loading={isLoading} current={current?.name} onSelect={setSelected} onCreate={() => setCreating(true)} />
        {current ? (
          <GroupDetail key={current.name} group={current} models={data?.models ?? []} onDeleted={() => setSelected(null)} />
        ) : (
          !isLoading && (
            <Card>
              <CardContent className="py-12 text-center text-sm text-muted-foreground">{t("selectOrCreate")}</CardContent>
            </Card>
          )
        )}
      </div>

      <GroupModelsDialog open={creating} onOpenChange={setCreating} models={data?.models ?? []} onSaved={(name) => setSelected(name)} />
    </div>
  );
}

function GroupDetail({ group, models, onDeleted }: { group: AccessGroup; models: AccessGroupCatalogModel[]; onDeleted: () => void }) {
  const t = useTranslations("accessGroups");
  const tl = useTranslations("subjectLimits");
  const params = useSearchParams();
  const [tab] = usePageTab(TABS, "models");
  const del = useDeleteAccessGroup();
  const [editing, setEditing] = useState(false);
  const href = (id: string) => {
    const q = new URLSearchParams(params.toString());
    q.set("group", group.name);
    q.set("tab", id);
    return `?${q}`;
  };

  function deleteGroup() {
    const question = t("deleteConfirm", { name: group.name, users: group.user_count });
    if (!window.confirm(group.has_limits ? `${question} ${t("deleteLimitsToo")}` : question)) return;
    del.mutate(group.name, {
      onSuccess: (r) => {
        toast.success(t("deleted", { name: group.name, users: r.revoked_users }));
        onDeleted();
      },
      onError: (e) => toast.error(e instanceof Error ? e.message : t("deleteFailed")),
    });
  }

  return (
    <Card className="min-w-0" data-testid="access-group-detail">
      <CardHeader className="flex flex-row items-start justify-between gap-4">
        <div className="min-w-0 space-y-1">
          <CardTitle className="flex flex-wrap items-center gap-2 font-mono text-lg break-all">
            {group.name}
            {group.is_default && (
              <Badge variant="outline" className="font-sans">
                {t("defaultBadge")}
              </Badge>
            )}
            {group.locked && (
              <Badge variant="outline" className="gap-1 font-sans">
                <Lock className="size-3" />
                {t("lockedBadge")}
              </Badge>
            )}
          </CardTitle>
          <p className="text-xs break-keep text-muted-foreground">
            {group.is_default
              ? t.rich("defaultNote", {
                  link: (text) => (
                    <Link href="/admin/policies" className="underline">
                      {text}
                    </Link>
                  ),
                })
              : t("personalOnlyNote")}
          </p>
        </div>
        {!group.is_default && (
          <Button
            size="sm"
            variant="outline"
            className="text-destructive hover:text-destructive"
            onClick={deleteGroup}
            disabled={group.locked || del.isPending}
            title={group.locked ? t("lockedDeleteHint") : undefined}
            data-testid="access-group-delete"
          >
            <Trash2 className="size-3.5" />
            {t("deleteGroup")}
          </Button>
        )}
      </CardHeader>
      <CardContent className="space-y-6">
        <PageTabs label={group.name} active={tab} tabs={TABS.map((id) => ({ id, label: t(`tab_${id}`), href: href(id) }))} />
        {tab === "teams" && <AdminTeamList accessGroup={group.name} />}
        {tab === "users" && <AccessGroupUsers group={group} />}
        {tab === "limits" && <SubjectLimits bare path={`/api/admin/limits/groups/${encodeURIComponent(group.name)}`} title={tl("ofGroup")} hint={tl(group.is_default ? "defaultGroupHint" : "groupHint")} />}
        {tab === "models" && (
          <section className="space-y-2">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-medium">{t("modelsSection", { count: group.models.length })}</h3>
              <Button size="sm" variant="outline" onClick={() => setEditing(true)} data-testid="access-group-edit-models">
                <Pencil className="size-3.5" />
                {t("editModels")}
              </Button>
            </div>
            {group.models.length === 0 && <p className="text-sm break-keep text-muted-foreground">{t("lostModels")}</p>}
            <div className="flex flex-wrap gap-1.5">
              {group.models.map((m) => (
                <Badge key={m.model_name} variant="secondary" className="gap-1 font-mono" title={m.locked ? t("lockedMemberHint") : undefined}>
                  <Link href={`/models/${m.model_name.split("/").map(encodeURIComponent).join("/")}`} className="hover:underline">
                    {m.model_name}
                  </Link>
                  {m.locked && <Lock className="size-3" />}
                </Badge>
              ))}
            </div>
          </section>
        )}
      </CardContent>

      <GroupModelsDialog open={editing} onOpenChange={setEditing} models={models} group={group} />
    </Card>
  );
}

export default function Page() {
  return (
    <AdminPage>
      <Suspense>
        <AccessGroupsPage />
      </Suspense>
    </AdminPage>
  );
}
