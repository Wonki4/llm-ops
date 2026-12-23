"use client";

// Where the budgets and limits of a team are set: the team itself, each member alike, and single
// members. A team admin sets those of the members, a super user the team's as well.

import { useState } from "react";
import { ChevronRight, Plus } from "lucide-react";
import { useTranslations } from "next-intl";

import { SubjectLimits } from "@/components/subject-limits";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { useTeamMembers } from "@/hooks/use-api";
import { useDebounced } from "@/hooks/use-debounced";
import { useOwnMembers } from "@/hooks/use-subject-limits";
import { money } from "@/lib/model-budgets";
import type { OwnMember } from "@/lib/subject-limits";
import { cn } from "@/lib/utils";

const PAGE = 10;
const CHOICES = 20;

/** Asks for one of the team's members. */
function PickMember({ teamId, onPick, onClose }: { teamId: string; onPick: (userId: string) => void; onClose: () => void }) {
  const t = useTranslations("subjectLimits");
  const [search, setSearch] = useState("");
  const settled = useDebounced(search.trim(), 300);
  const members = useTeamMembers(teamId, 1, CHOICES, settled);
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("addMember")}</DialogTitle>
          <DialogDescription>{t("addMemberHint")}</DialogDescription>
        </DialogHeader>
        <Input type="search" autoFocus value={search} onChange={(e) => setSearch(e.target.value)} placeholder={t("searchMemberId")} aria-label={t("searchMemberId")} />
        {members.isError && (
          <p role="alert" className="text-sm text-destructive">
            {members.error.message}
          </p>
        )}
        {members.data && (
          <ul className="max-h-72 overflow-y-auto rounded-md border text-sm">
            {members.data.members.map((x) => (
              <li key={x.user_id}>
                <button type="button" className="w-full px-3 py-2 text-left hover:bg-muted" onClick={() => onPick(x.user_id)}>
                  {x.user_id}
                </button>
              </li>
            ))}
            {!members.data.members.length && <li className="px-3 py-2 text-muted-foreground">{t("noMember")}</li>}
          </ul>
        )}
        {members.data && members.data.total > CHOICES && <p className="text-xs text-muted-foreground">{t("moreMembers", { count: members.data.total - CHOICES })}</p>}
      </DialogContent>
    </Dialog>
  );
}

function MemberLine({ member }: { member: OwnMember }) {
  const t = useTranslations("subjectLimits");
  const budget = member.boost?.budget ?? member.budget;
  const values = [
    [t("spent"), money(member.spent)],
    [t("budget"), budget === null ? t("noLimit") : money(budget)],
    ["TPM", member.tpm?.toLocaleString() ?? t("noLimit")],
    ["RPM", member.rpm?.toLocaleString() ?? t("noLimit")],
  ];
  return (
    <>
      <span className="min-w-0 flex-1 space-y-0.5">
        <span className="block font-medium break-all">{member.name || member.user_id}</span>
        {member.name && <span className="block text-xs text-muted-foreground">{member.user_id}</span>}
        <span className="flex flex-wrap gap-1 empty:hidden">
          {member.models > 0 && <Badge variant="outline">{t("ownModels", { count: member.models })}</Badge>}
          {member.boost && <Badge variant="outline">{t("raisedNow")}</Badge>}
        </span>
      </span>
      <dl className="grid shrink-0 grid-cols-2 gap-x-6 gap-y-1 text-right max-sm:w-full max-sm:pl-6 sm:grid-cols-4">
        {values.map(([name, value]) => (
          <div key={name} className="sm:w-24">
            <dt className="text-xs text-muted-foreground">{name}</dt>
            <dd className="tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
    </>
  );
}

function OwnMembers({ teamId }: { teamId: string }) {
  const t = useTranslations("subjectLimits");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const [open, setOpen] = useState<string | null>(null);
  const [added, setAdded] = useState<string | null>(null);
  const [picking, setPicking] = useState(false);
  const settled = useDebounced(search.trim(), 300);
  const query = useOwnMembers(teamId, settled, page, PAGE);
  const total = query.data?.total ?? 0;
  const items = query.data?.items ?? [];
  // Someone just picked is not in the list before something is saved for them.
  const isNew = added !== null && !items.some((x) => x.user_id === added);
  const table = (userId: string) => ({ path: `/api/teams/${teamId}/limits/members/${encodeURIComponent(userId)}`, title: t("ofMember", { name: userId }), hint: t("memberHint") });

  return (
    <Card>
      <CardContent className="space-y-3">
        <div className="flex items-start justify-between gap-3">
          <div className="space-y-1">
            <h3 className="text-base leading-6 font-semibold">{t("ownMembers")}</h3>
            <p className="text-sm break-keep text-muted-foreground">{t("ownMembersHint")}</p>
          </div>
          <Button type="button" size="sm" variant="outline" className="shrink-0" onClick={() => setPicking(true)}>
            <Plus className="size-3.5" />
            {t("addMember")}
          </Button>
        </div>
        {(total > PAGE || settled) && (
          <Input
            type="search"
            className="max-w-xs"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setPage(1);
            }}
            placeholder={t("searchMember")}
            aria-label={t("searchMember")}
          />
        )}
        {query.isError && (
          <p role="alert" className="text-sm text-destructive">
            {t("loadError")} {query.error.message}
          </p>
        )}
        {isNew && <div className="rounded-lg border p-4"><SubjectLimits bare startEditing onCancel={() => setAdded(null)} {...table(added)} /></div>}
        {items.length > 0 && (
          <ul className="divide-y rounded-lg border text-sm">
            {items.map((member) => {
              const isOpen = open === member.user_id;
              return (
                <li key={member.user_id}>
                  <button
                    type="button"
                    aria-expanded={isOpen}
                    className="flex w-full flex-wrap items-center gap-x-2 gap-y-3 px-3 py-3 text-left hover:bg-muted/50"
                    onClick={() => setOpen(isOpen ? null : member.user_id)}
                  >
                    <ChevronRight className={cn("size-4 shrink-0 text-muted-foreground transition-transform", isOpen && "rotate-90")} />
                    <MemberLine member={member} />
                  </button>
                  {isOpen && <div className="border-t bg-muted/20 p-4"><SubjectLimits bare {...table(member.user_id)} /></div>}
                </li>
              );
            })}
          </ul>
        )}
        {query.data && !items.length && !isNew && <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">{t(settled ? "noMember" : "noOwnMembers")}</p>}
        {total > PAGE && (
          <div className="flex items-center justify-end gap-2">
            <Button type="button" variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>
              {t("previous")}
            </Button>
            <span className="text-sm text-muted-foreground tabular-nums">
              {page} / {Math.ceil(total / PAGE)}
            </span>
            <Button type="button" variant="outline" size="sm" disabled={page * PAGE >= total} onClick={() => setPage(page + 1)}>
              {t("next")}
            </Button>
          </div>
        )}
        {picking && (
          <PickMember
            teamId={teamId}
            onClose={() => setPicking(false)}
            onPick={(userId) => {
              setAdded(userId);
              setOpen(userId);
              setPicking(false);
            }}
          />
        )}
      </CardContent>
    </Card>
  );
}

export function TeamLimitSettings({ teamId }: { teamId: string }) {
  const t = useTranslations("subjectLimits");
  const path = `/api/teams/${teamId}/limits`;
  return (
    <div className="space-y-6">
      <SubjectLimits path={`${path}/team`} title={t("ofTeam")} hint={t("teamHint")} readOnlyNote={t("teamReadOnly")} />
      <SubjectLimits path={`${path}/each-member`} title={t("ofEachMember")} hint={t("eachMemberHint")} />
      <OwnMembers teamId={teamId} />
    </div>
  );
}
