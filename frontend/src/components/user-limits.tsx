"use client";

// The budgets and limits on the page of one person: those of their teams to look at, those of a
// key to change. The person's own are a table on the page itself.

import { Fragment, useMemo, useState } from "react";
import { ChevronRight, Loader2, UserMinus } from "lucide-react";
import { useTranslations } from "next-intl";
import Link from "next/link";
import { toast } from "sonner";

import { ModelLimitEditor } from "@/components/model-limit-editor";
import { SubjectLimits } from "@/components/subject-limits";
import { ToneBadge, useStateName } from "@/components/state-badge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useAdminUpdateKeyLimits, useModels } from "@/hooks/use-api";
import { useLimitsTable } from "@/hooks/use-subject-limits";
import { parseServerDate, useLocaleTag } from "@/lib/locale";
import { money } from "@/lib/model-budgets";
import type { AdminUserKey, AdminUserTeam } from "@/types";
import { cn } from "@/lib/utils";

function TeamRow({ team, userId, onRemove }: { team: AdminUserTeam; userId: string; onRemove: () => void }) {
  const t = useTranslations("adminUsers");
  const tl = useTranslations("subjectLimits");
  const membershipName = useStateName("membership");
  const tag = useLocaleTag();
  const [open, setOpen] = useState(false);
  const path = `/api/teams/${team.team_id}/limits/members/${encodeURIComponent(userId)}`;
  const table = useLimitsTable(path);
  const total = table.data?.rows[0];
  const name = team.team_alias || team.team_id;
  const settings = `/admin/teams/${team.team_id}?tab=budget`;
  const shown = (value: number | null | undefined, asText: (value: number) => string) => (!total ? "-" : value == null ? tl("noLimit") : asText(value));
  return (
    <Fragment>
      <TableRow>
        <TableCell>
          <button type="button" className="flex items-center gap-2 text-left" aria-expanded={open} aria-label={tl("ofMember", { name })} onClick={() => setOpen(!open)}>
            <ChevronRight className={cn("size-4 shrink-0 text-muted-foreground transition-transform", open && "rotate-90")} />
            <span>
              <span className="font-medium">{name}</span>
              {team.team_alias && <span className="block font-mono text-xs text-muted-foreground">{team.team_id}</span>}
            </span>
          </button>
        </TableCell>
        <TableCell>
          {team.is_admin ? <Badge className="bg-blue-100 text-blue-700 hover:bg-blue-100">{t("badgeTeamAdmin")}</Badge> : <Badge variant="outline">{t("badgeMember")}</Badge>}
        </TableCell>
        <TableCell className="text-right tabular-nums">{total ? money(total.spent ?? 0) : "-"}</TableCell>
        <TableCell className="text-right tabular-nums">{shown(table.data?.boost?.budget ?? total?.budget, money)}</TableCell>
        <TableCell className="text-right tabular-nums">{shown(total?.tpm, (x) => x.toLocaleString())}</TableCell>
        <TableCell className="text-right tabular-nums">{shown(total?.rpm, (x) => x.toLocaleString())}</TableCell>
        <TableCell className="text-sm text-muted-foreground">
          {team.expires_at ? parseServerDate(team.expires_at).toLocaleDateString(tag, { year: "numeric", month: "2-digit", day: "2-digit" }) : "-"}
          {team.expiry_status && team.expiry_status !== "active" && (
            <ToneBadge tone="quiet" className="ml-2">{membershipName(team.expiry_status)}</ToneBadge>
          )}
        </TableCell>
        <TableCell className="text-right">
          <Button variant="ghost" size="sm" className="text-destructive hover:text-destructive" onClick={onRemove}>
            <UserMinus className="mr-1 size-3.5" />
            {t("leaveButton")}
          </Button>
        </TableCell>
      </TableRow>
      {open && (
        <TableRow className="hover:bg-transparent">
          <TableCell colSpan={8} className="bg-muted/20 p-4 whitespace-normal">
            {/* On a phone the row is wider than the screen, so this stays in view by itself. */}
            <div className="max-sm:sticky max-sm:left-4 max-sm:w-[calc(100vw-4rem)]">
              <SubjectLimits
                bare
                readOnly
                path={path}
                title={t("limitsInTeam", { team: name })}
                hint={tl("memberHint")}
                readOnlyNote={
                  <Link href={settings} className="text-primary hover:underline">
                    {t("changeInTeam")}
                  </Link>
                }
              />
            </div>
          </TableCell>
        </TableRow>
      )}
    </Fragment>
  );
}

/** A person's teams, with what applies to them there. It is set in the team's settings. */
export function UserTeams({ teams, userId, onRemove }: { teams: AdminUserTeam[]; userId: string; onRemove: (team: AdminUserTeam) => void }) {
  const t = useTranslations("adminUsers");
  const tl = useTranslations("subjectLimits");
  return (
    <div className="space-y-2">
      <p className="text-sm break-keep text-muted-foreground">{t("teamsHint")}</p>
      <div className="rounded-lg border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{t("colTeam")}</TableHead>
              <TableHead>{t("colRole")}</TableHead>
              <TableHead className="text-right">{tl("spent")}</TableHead>
              <TableHead className="text-right">{tl("budget")}</TableHead>
              <TableHead className="text-right">TPM</TableHead>
              <TableHead className="text-right">RPM</TableHead>
              <TableHead>{t("colExpiry")}</TableHead>
              <TableHead className="w-16 text-right" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {teams.map((team) => (
              <TeamRow key={team.team_id} team={team} userId={userId} onRemove={() => onRemove(team)} />
            ))}
          </TableBody>
        </Table>
      </div>
    </div>
  );
}

type PerModel = Record<string, number>;

/** The limits per model a key itself still has in LiteLLM, without those it gets from its team. */
const oldLimits = (key: AdminUserKey): { tpm: PerModel; rpm: PerModel } => ({
  tpm: (!key.model_tpm_inherited && key.model_tpm_limit) || {},
  rpm: (!key.model_rpm_inherited && key.model_rpm_limit) || {},
});

/** New ones are not made in LiteLLM any more, so this only changes or removes what is there. */
function OldKeyLimits({ userId, apiKey }: { userId: string; apiKey: AdminUserKey }) {
  const t = useTranslations("adminUsers");
  const { data: models } = useModels();
  const options = useMemo(() => (models ?? []).map((m) => ({ value: m.model_name, label: m.catalog?.display_name || m.model_name })), [models]);
  const [limits, setLimits] = useState(() => oldLimits(apiKey));
  const [initial] = useState(limits);
  const update = useAdminUpdateKeyLimits();
  const save = () =>
    update.mutate(
      { userId, token: apiKey.token, modelTpmLimit: limits.tpm, modelRpmLimit: limits.rpm },
      { onSuccess: () => toast.success(t("keyLimitsUpdated")), onError: (e) => toast.error(e instanceof Error ? e.message : t("updateFailed")) },
    );
  return (
    <section className="space-y-3 border-t pt-4">
      <div className="space-y-1">
        <h3 className="text-base leading-6 font-semibold">{t("oldLimits")}</h3>
        <p className="text-sm break-keep text-muted-foreground">{t("oldLimitsHint")}</p>
      </div>
      <ModelLimitEditor initialTpm={initial.tpm} initialRpm={initial.rpm} models={options} onChange={(tpm, rpm) => setLimits({ tpm, rpm })} />
      <div className="flex justify-end">
        <Button type="button" variant="outline" onClick={save} disabled={update.isPending}>
          {update.isPending && <Loader2 className="size-4 animate-spin" />}
          {t("oldLimitsSave")}
        </Button>
      </div>
    </section>
  );
}

export function KeyLimitsDialog({ userId, apiKey, onClose }: { userId: string; apiKey: AdminUserKey; onClose: () => void }) {
  const t = useTranslations("adminUsers");
  const tl = useTranslations("subjectLimits");
  const name = apiKey.key_alias || apiKey.key_name || `${apiKey.token.slice(0, 12)}…`;
  const old = oldLimits(apiKey);
  const hasOld = Object.keys(old.tpm).length + Object.keys(old.rpm).length > 0;
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] grid-cols-[minmax(0,1fr)] overflow-y-auto sm:max-w-4xl">
        <DialogHeader>
          <DialogTitle className="break-all">{name}</DialogTitle>
          <DialogDescription>{t("keyDialogHint")}</DialogDescription>
        </DialogHeader>
        <SubjectLimits bare path={`/api/admin/limits/keys/${apiKey.token}`} title={tl("ofKey")} hint={tl("keyHint")} />
        {hasOld && <OldKeyLimits userId={userId} apiKey={apiKey} />}
      </DialogContent>
    </Dialog>
  );
}
