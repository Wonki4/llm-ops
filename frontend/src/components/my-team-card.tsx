"use client";

// A team in the list of the user's teams, with what was spent in it.

import Link from "next/link";
import { Boxes, Key } from "lucide-react";
import { useTranslations } from "next-intl";

import { usePeriodText } from "@/components/budget-period";
import { ClampedDescription } from "@/components/clamped-description";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { grantEntries, hasAllTeamModels } from "@/lib/access-groups";
import { draftOf } from "@/lib/budget-periods";
import { money } from "@/lib/model-budgets";
import { filled, type HeldSpend, type TeamSpend } from "@/lib/team-budgets";
import { cn } from "@/lib/utils";
import type { Team } from "@/types";

const TEXT = { used_up: "text-destructive", near: "text-amber-700 dark:text-amber-400" };
const BAR = { used_up: "bg-destructive", near: "bg-amber-500" };

/** "This month $12.00 / $20.00" above a bar. Without a budget the place of both stays empty. */
function Spend({ name, held: { spent, budget, period, window } }: { name: string; held: HeldSpend }) {
  const t = useTranslations("teams");
  const tb = useTranslations("modelBudgets");
  const text = usePeriodText();
  const full = filled({ spent, budget });
  const amount = window ? text.spent(spent, window) : period ? money(spent) : t("untilNow", { spent: money(spent) });
  return (
    <div className="space-y-1.5">
      <div className="flex items-baseline justify-between gap-3">
        <span className="shrink-0 text-muted-foreground">{name}</span>
        <span className="text-right break-keep tabular-nums">
          <span className={cn("font-semibold", full?.state && TEXT[full.state])}>
            {amount}
            {full?.state === "used_up" && <span className="text-xs whitespace-nowrap"> {tb("usedUp")}</span>}
          </span>{" "}
          {budget !== null && (
            <span className="whitespace-nowrap text-muted-foreground">
              / {money(budget)}
              {/* "Since December 20" alone would not say how long. */}
              {draftOf(period).choice === "custom" && ` · ${text.period(period)}`}
            </span>
          )}
        </span>
      </div>
      <div aria-hidden className={cn("h-1.5 overflow-hidden rounded-full", full && "bg-muted")}>
        {full && <div className={cn("h-full rounded-full", full.state ? BAR[full.state] : "bg-primary")} style={{ width: `${full.percent}%` }} />}
      </div>
    </div>
  );
}

const WAITING = <div className="h-8 animate-pulse rounded bg-muted" />;

/** `spend` comes later than the team. */
export function MyTeamCard({ team, spend, isWaiting }: { team: Team; spend: TeamSpend | undefined; isWaiting: boolean }) {
  const t = useTranslations("teams");
  return (
    <Link href={`/teams/${team.team_id}`}>
      <Card className="h-full cursor-pointer transition-shadow hover:shadow-md">
        <CardHeader>
          <CardTitle className="text-base">{team.team_alias}</CardTitle>
          {team.description && <ClampedDescription text={team.description} />}
        </CardHeader>
        <CardContent className="mt-auto space-y-5">
          {(spend || isWaiting) && (
            <div className="space-y-3 text-sm">
              {spend ? <Spend name={t("wholeTeam")} held={spend.team} /> : WAITING}
              {spend ? <Spend name={t("me")} held={spend.me} /> : WAITING}
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="secondary">
              <Boxes />
              {hasAllTeamModels(team) ? t("allModels") : t("modelCount", { count: grantEntries(team.models).length })}
            </Badge>
            {spend && (
              <Badge variant="secondary">
                <Key />
                {t("myKeys", { count: spend.my_keys })}
              </Badge>
            )}
          </div>
        </CardContent>
      </Card>
    </Link>
  );
}
