"use client";

import { PageHead } from "@/components/page-head";
import { useAsk } from "@/components/confirm-dialog";
import { ModelDemandPanel } from "@/components/model-demand";

import { Suspense, use, useState } from "react";
import Link from "next/link";
import { toast } from "sonner";
import {
  Loader2,
  ShieldCheck,
  Mail,
  Pencil,
  UserPlus,
} from "lucide-react";
import { useTranslations } from "next-intl";
import { day, minute } from "@/lib/format";
import { money } from "@/lib/model-budgets";

import {
  useAdminUserDetail,
  useAdminRemoveUserFromTeam,
  useAdminAssignUserToTeam,
  useDiscoverTeams,
} from "@/hooks/use-api";
import type { AdminUserKey, AdminUserTeam } from "@/types";
import { Badge } from "@/components/ui/badge";
import { ModelLimitOverrides } from "@/components/model-limit-overrides";
import { AdminPage } from "@/components/admin-page";
import { usePageTab } from "@/components/page-tabs";
import { NumberStrip } from "@/components/number-strip";
import { PersonalAccessCard } from "@/components/personal-access-card";
import { SubjectLimits } from "@/components/subject-limits";
import { KeyLimitsDialog, UserTeams } from "@/components/user-limits";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

function AdminUserDetailPage({
  params,
}: {
  params: Promise<{ userId: string }>;
}) {
  const [tab] = usePageTab(["teams", "personal", "keys"], "teams");
  const t = useTranslations("adminUsers");
  const tc = useTranslations("common");
  const tl = useTranslations("subjectLimits");

  const { userId: rawUserId } = use(params);
  const userId = decodeURIComponent(rawUserId);
  const { data, isLoading, error } = useAdminUserDetail(userId);
  const removeFromTeamMutation = useAdminRemoveUserFromTeam();
  const ask = useAsk();

  const [editingKey, setEditingKey] = useState<AdminUserKey | null>(null);
  const [assignOpen, setAssignOpen] = useState(false);
  const [assignTeamId, setAssignTeamId] = useState("");
  const [assignRole, setAssignRole] = useState<"user" | "admin">("user");
  const [assignSearch, setAssignSearch] = useState("");
  const assignMutation = useAdminAssignUserToTeam();
  const { data: allTeams } = useDiscoverTeams();

  const removeFromTeam = (team: AdminUserTeam) =>
    ask("removeMember", { user: userId, team: team.team_alias || team.team_id }, async () => {
      await removeFromTeamMutation.mutateAsync({ userId, teamId: team.team_id });
      toast.success(t("removedFromTeam"));
    });

  const handleAssignToTeam = () => {
    if (!assignTeamId) {
      toast.error(t("selectTeamError"));
      return;
    }
    assignMutation.mutate(
      { userId, teamId: assignTeamId, role: assignRole },
      {
        onSuccess: () => {
          toast.success(t("addedToTeam"));
          setAssignOpen(false);
          setAssignTeamId("");
          setAssignRole("user");
          setAssignSearch("");
        },
        onError: (err) =>
          toast.error(err instanceof Error ? err.message : t("addToTeamFailed")),
      },
    );
  };

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-16">
        <Loader2 className="size-6 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (error || !data) {
    return (
      <div className="space-y-6">
        <PageHead title={userId} back={{ menu: "adminUsers" }} />
        <div className="rounded-lg border border-dashed p-8 text-center">
          <p className="text-muted-foreground">
            {error instanceof Error ? error.message : t("userLoadError")}
          </p>
        </div>
      </div>
    );
  }

  const { user, keys, teams } = data;

  return (
    <div className="space-y-6">
      <PageHead
        title={user.user_id}
        back={{ menu: "adminUsers" }}
        badge={user.global_role === "super_user" ? (
          <Badge className="bg-purple-100 text-purple-700 hover:bg-purple-100">
            <ShieldCheck className="size-3 mr-1" />
            {t("badgeAdmin")}
          </Badge>
        ) : (
          <Badge variant="outline">{t("badgeUser")}</Badge>
        )}
        description={<>
          {user.display_name || t("noName")}
          {user.email && (
            <>
              <span className="mx-2">·</span>
              <span className="inline-flex items-center gap-1">
                <Mail className="size-3.5" />
                {user.email}
              </span>
            </>
          )}
        </>}
        actions={
          <Button onClick={() => setAssignOpen(true)}>
            <UserPlus className="size-4" />
            {t("addToTeamButton")}
          </Button>
        }
        tab={tab}
        tabs={[
          { id: "teams", label: t("tabTeams", { count: teams.length }), href: "?tab=teams" },
          { id: "personal", label: t("tabPersonal"), href: "?tab=personal" },
          { id: "keys", label: t("tabKeys", { count: keys.length }), href: "?tab=keys" },
        ]}
      />

      <NumberStrip
        cells={[
          { label: t("statTotalUsage"), value: money(user.spend) },
          { label: t("statKeys"), value: t("countUnit", { count: keys.length }) },
          { label: t("statTeams"), value: t("countUnit", { count: teams.length }) },
          { label: t("statJoinedAt"), value: day(user.created_at) },
        ]}
      />

      {tab === "personal" && <div className="space-y-4">
        <PersonalAccessCard userId={user.user_id} profile={user} personalKeyCount={keys.filter((k) => k.personal).length} />
        <SubjectLimits path={`/api/admin/limits/users/${encodeURIComponent(user.user_id)}`} title={tl("ofPerson")} hint={tl("personHint")} />
      </div>}
      {tab === "teams" && (
        teams.length === 0 ? (
          <div className="rounded-lg border border-dashed p-8 text-center">
            <p className="text-sm text-muted-foreground">{t("noTeams")}</p>
          </div>
        ) : (
          <UserTeams teams={teams} userId={user.litellm_user_id ?? user.user_id} onRemove={removeFromTeam} />
        )
      )}
      {tab === "keys" && (
        keys.length === 0 ? (
          <div className="rounded-lg border border-dashed p-8 text-center">
            <p className="text-sm text-muted-foreground">{t("noKeys")}</p>
          </div>
        ) : (
          <div className="rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("colAlias")}</TableHead>
                  <TableHead>{t("colTeam")}</TableHead>
                  <TableHead>{t("colModel")}</TableHead>
                  <TableHead className="text-right">{t("colUsage")}</TableHead>
                  <TableHead className="text-right">{t("colOwnBudget")}</TableHead>
                  <TableHead className="text-right">TPM</TableHead>
                  <TableHead className="text-right">RPM</TableHead>
                  <TableHead>{t("colCreatedAt")}</TableHead>
                  <TableHead className="w-16 text-right" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {keys.map((k) => (
                  <TableRow key={k.token}>
                    <TableCell>
                      <div className="font-medium">
                        {k.key_alias || k.key_name || "-"}
                      </div>
                      <div className="font-mono text-xs text-muted-foreground">
                        {k.token.slice(0, 12)}...
                      </div>
                    </TableCell>
                    <TableCell>
                      {k.team_id ? (
                        <Link
                          href={`/teams/${k.team_id}`}
                          className="font-mono text-xs hover:underline"
                        >
                          {k.team_id}
                        </Link>
                      ) : (
                        <span className="text-muted-foreground">-</span>
                      )}
                    </TableCell>
                    <TableCell>
                      {k.models.length === 0 ? (
                        <span className="text-xs text-muted-foreground">{t("modelAll")}</span>
                      ) : (
                        <div className="flex flex-wrap gap-1">
                          {k.models.slice(0, 3).map((m) => (
                            <Badge key={m} variant="outline" className="text-xs">
                              {m}
                            </Badge>
                          ))}
                          {k.models.length > 3 && (
                            <Badge variant="outline" className="text-xs">
                              +{k.models.length - 3}
                            </Badge>
                          )}
                        </div>
                      )}
                    </TableCell>
                    <TableCell className="text-right tabular-nums">
                      {money(k.spend)}
                    </TableCell>
                    <TableCell className="text-right tabular-nums text-muted-foreground">
                      {k.max_budget == null ? "-" : money(k.max_budget)}
                    </TableCell>
                    <TableCell className="text-right tabular-nums text-muted-foreground">
                      {k.tpm_limit?.toLocaleString() ?? "-"}
                      <ModelLimitOverrides limits={k.model_tpm_limit} inherited={k.model_tpm_inherited} />
                    </TableCell>
                    <TableCell className="text-right tabular-nums text-muted-foreground">
                      {k.rpm_limit?.toLocaleString() ?? "-"}
                      <ModelLimitOverrides limits={k.model_rpm_limit} inherited={k.model_rpm_inherited} />
                    </TableCell>
                    <TableCell className="text-sm text-muted-foreground">
                      {minute(k.created_at)}
                    </TableCell>
                    <TableCell className="text-right">
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => setEditingKey(k)}
                      >
                        <Pencil className="size-3.5 mr-1" />
                        {tc("edit")}
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )
      )}

      <ModelDemandPanel scope="user" subject={user.litellm_user_id ?? userId} admin keys={keys}/>

      {editingKey && <KeyLimitsDialog userId={userId} apiKey={editingKey} onClose={() => setEditingKey(null)} />}

      <Dialog
        open={assignOpen}
        onOpenChange={(open) => {
          setAssignOpen(open);
          if (!open) {
            setAssignTeamId("");
            setAssignRole("user");
            setAssignSearch("");
          }
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("addToTeamTitle")}</DialogTitle>
            <DialogDescription>
              <span className="font-medium">{user.user_id}</span> {t("addToTeamDescription")}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 py-2">
            <div className="space-y-2">
              <Label htmlFor="team-search">{t("teamSearchLabel")}</Label>
              <Input
                id="team-search"
                placeholder={t("teamSearchPlaceholder")}
                value={assignSearch}
                onChange={(e) => setAssignSearch(e.target.value)}
              />
              <div className="max-h-60 overflow-y-auto rounded-md border">
                {(() => {
                  const memberTeamIds = new Set(teams.map((t_) => t_.team_id));
                  const q = assignSearch.trim().toLowerCase();
                  const candidates = (allTeams ?? [])
                    .filter((t_) => !memberTeamIds.has(t_.team_id))
                    .filter((t_) => {
                      if (!q) return true;
                      return (
                        t_.team_id.toLowerCase().includes(q) ||
                        (t_.team_alias ?? "").toLowerCase().includes(q)
                      );
                    });
                  if (candidates.length === 0) {
                    return (
                      <div className="p-4 text-sm text-muted-foreground text-center">
                        {t("noAvailableTeams")}
                      </div>
                    );
                  }
                  return candidates.map((t_) => (
                    <button
                      key={t_.team_id}
                      type="button"
                      onClick={() => setAssignTeamId(t_.team_id)}
                      className={`w-full text-left px-3 py-2 text-sm hover:bg-muted/50 border-b last:border-b-0 ${
                        assignTeamId === t_.team_id ? "bg-muted" : ""
                      }`}
                    >
                      <div className="font-medium">
                        {t_.team_alias || t_.team_id}
                      </div>
                      {t_.team_alias && (
                        <div className="font-mono text-xs text-muted-foreground">
                          {t_.team_id}
                        </div>
                      )}
                    </button>
                  ));
                })()}
              </div>
            </div>
            <div className="space-y-2">
              <Label>{t("roleLabel")}</Label>
              <div className="flex gap-2">
                <Button
                  type="button"
                  variant={assignRole === "user" ? "default" : "outline"}
                  size="sm"
                  onClick={() => setAssignRole("user")}
                >
                  {t("badgeMember")}
                </Button>
                <Button
                  type="button"
                  variant={assignRole === "admin" ? "default" : "outline"}
                  size="sm"
                  onClick={() => setAssignRole("admin")}
                >
                  {t("badgeTeamAdmin")}
                </Button>
              </div>
            </div>
          </div>
          <DialogFooter>
            <DialogClose asChild>
              <Button variant="outline">{tc("cancel")}</Button>
            </DialogClose>
            <Button
              onClick={handleAssignToTeam}
              disabled={!assignTeamId || assignMutation.isPending}
            >
              {assignMutation.isPending && (
                <Loader2 className="size-4 mr-1 animate-spin" />
              )}
              {t("addButton")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

export default function Page(props:{params:Promise<{userId:string}>}){return <AdminPage><Suspense><AdminUserDetailPage {...props} /></Suspense></AdminPage>;}
