"use client";

// The budgets and limits of everyone without values of their own, who has them, and those of each person.

import { useState } from "react";
import { ChevronRight } from "lucide-react";
import { useTranslations } from "next-intl";
import Link from "next/link";

import { usePeriodText } from "@/components/budget-period";
import { usePageTab } from "@/components/page-tabs";
import { PeopleCounts, PeopleLimits } from "@/components/people-limits";
import { PersonalRequestSettings } from "@/components/personal-budget-requests-admin";
import { Pager, SubjectLimits } from "@/components/subject-limits";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAccessGroups } from "@/hooks/use-api";
import { useDebounced } from "@/hooks/use-debounced";
import { useOwnSubjects } from "@/hooks/use-subject-limits";
import type { RateLimitScope } from "@/lib/model-rate-limits";
import { money } from "@/lib/model-budgets";
import { settingsOf, type OwnSubject } from "@/lib/subject-limits";

const SCOPES: RateLimitScope[] = ["user", "team", "team_user", "key"];
const PAGE = 10;

function useNames(item: OwnSubject): [name: string, more: string | null] {
  const t = useTranslations("subjectLimits");
  const team = item.team_alias || item.team_id;
  const person = item.name || item.user_id;
  if (item.scope === "user") return [person, item.name && item.user_id];
  if (item.scope === "team") return [team, item.team_alias && item.team_id];
  if (item.scope === "team_user") return [item.user_id ? person : t("everyMember"), team];
  return [item.key_alias || `${item.key_hash.slice(0, 12)}…`, item.key_owner];
}

const LINE = "flex flex-wrap items-center gap-3 px-3 py-2.5";

function OwnLine({ item }: { item: OwnSubject }) {
  const t = useTranslations("subjectLimits");
  const text = usePeriodText();
  const [name, more] = useNames(item);
  const href = settingsOf(item);
  const values = [
    { label: t("budget"), value: item.budget === null ? t("noLimit") : item.period ? text.budget(item.budget, item.period) : money(item.budget), own: item.own_budget },
    { label: "TPM", value: item.tpm?.toLocaleString() ?? t("noLimit"), own: item.own_rate },
    { label: "RPM", value: item.rpm?.toLocaleString() ?? t("noLimit"), own: item.own_rate },
  ];
  const line = (
    <>
      <span className="min-w-0 flex-1 space-y-0.5 max-sm:basis-2/3">
        <span className="block font-medium break-all">{name}</span>
        {more && <span className="block text-xs break-all text-muted-foreground">{more}</span>}
        {item.models > 0 && <Badge variant="outline">{t("ownModels", { count: item.models })}</Badge>}
      </span>
      <dl className="grid shrink-0 grid-cols-3 gap-x-6 text-right max-sm:order-last max-sm:w-full max-sm:text-left">
        {values.map(({ label, value, own }) => (
          <div key={label} className="sm:w-28">
            <dt className="text-xs text-muted-foreground">{label}</dt>
            <dd className={own ? "tabular-nums" : "text-muted-foreground tabular-nums"}>{value}</dd>
          </div>
        ))}
      </dl>
      {href ? <ChevronRight className="size-4 shrink-0 text-muted-foreground" /> : <span className="w-4 max-sm:hidden" />}
    </>
  );
  return href ? (
    <Link href={href} className={`${LINE} hover:bg-muted/50`}>
      {line}
    </Link>
  ) : (
    <div className={LINE}>{line}</div>
  );
}

/** The access groups with values, the one that counts first for someone in several on top. */
function GroupsWithValues() {
  const t = useTranslations("subjectLimits");
  const query = useAccessGroups();
  const groups = query.data?.groups.map((group, i) => ({ ...group, place: i + 1 })).filter((group) => group.has_limits);
  return (
    <Card>
      <CardContent className="space-y-3">
        <div className="space-y-1">
          <h3 className="text-base leading-6 font-semibold">{t("groups")}</h3>
          <p className="text-sm break-keep text-muted-foreground">{t("groupsHint")}</p>
        </div>
        {query.isError && (
          <p role="alert" className="text-sm text-destructive">
            {query.error.message}
          </p>
        )}
        {groups && groups.length > 0 && (
          <ul className="divide-y rounded-lg border text-sm">
            {groups.map(({ name, place, user_count }) => (
              <li key={name}>
                <Link href={`/admin/access-groups?group=${encodeURIComponent(name)}&tab=limits`} className={`${LINE} hover:bg-muted/50`}>
                  <span className="text-xs text-muted-foreground tabular-nums">{place}</span>
                  <span className="min-w-0 flex-1 font-mono break-all">{name}</span>
                  <span className="shrink-0 text-xs text-muted-foreground">{t("people", { count: user_count })}</span>
                  <ChevronRight className="size-4 shrink-0 text-muted-foreground" />
                </Link>
              </li>
            ))}
          </ul>
        )}
        {groups?.length === 0 && (
          <p className="rounded-lg border border-dashed p-4 text-sm break-keep text-muted-foreground">
            {t.rich("noGroupValues", { link: (text) => <Link href="/admin/access-groups" className="underline">{text}</Link> })}
          </p>
        )}
      </CardContent>
    </Card>
  );
}

function OwnSubjects({ scope }: { scope: RateLimitScope }) {
  const t = useTranslations("subjectLimits");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);
  const settled = useDebounced(search.trim(), 300);
  const query = useOwnSubjects(scope, settled, page, PAGE);
  const { total = 0, items = [] } = query.data ?? {};
  return (
    <Card>
      <CardContent className="space-y-3">
        <div className="space-y-1">
          <h3 className="text-base leading-6 font-semibold">{t(`own_${scope}`)}</h3>
          <p className="text-sm break-keep text-muted-foreground">
            {t("ownHint")} {t("grayIsOther")}
          </p>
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
        {items.length > 0 && (
          <ul className="divide-y rounded-lg border text-sm">
            {items.map((item) => (
              <li key={`${item.team_id} ${item.user_id} ${item.key_hash}`}>
                <OwnLine item={item} />
              </li>
            ))}
          </ul>
        )}
        {query.data && !items.length && <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">{t(settled ? "noOwnFound" : "noOwn")}</p>}
        <Pager page={page} size={PAGE} total={total} onPage={setPage} />
      </CardContent>
    </Card>
  );
}

export function DefaultLimits() {
  const t = useTranslations("subjectLimits");
  const [scope, setScope] = usePageTab(SCOPES, "user", "for");
  return (
    <Tabs value={scope} onValueChange={setScope} className="space-y-4">
      <TabsList className="h-auto! max-w-full flex-wrap">
        {SCOPES.map((x) => (
          <TabsTrigger key={x} value={x}>
            {t(`each_${x}`)}
          </TabsTrigger>
        ))}
      </TabsList>
      {SCOPES.map((x) => (
        <TabsContent key={x} value={x} className="space-y-6">
          {x === "user" && <PeopleCounts />}
          <SubjectLimits path={`/api/admin/limits/defaults/${x}`} title={t(`default_${x}`)} hint={`${t(`defaultHint_${x}`)} ${t("besideOld")}`} />
          {x === "user" && <GroupsWithValues />}
          {x === "user" && <PersonalRequestSettings />}
          {x === "user" ? <PeopleLimits /> : <OwnSubjects scope={x} />}
        </TabsContent>
      ))}
    </Tabs>
  );
}
