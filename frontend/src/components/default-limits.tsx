"use client";

// The budgets and limits of everyone without values of their own, and who has them.

import { useState } from "react";
import { ChevronRight } from "lucide-react";
import { useTranslations } from "next-intl";
import Link from "next/link";

import { usePageTab } from "@/components/page-tabs";
import { Pager, SubjectLimits } from "@/components/subject-limits";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useDebounced } from "@/hooks/use-debounced";
import { useOwnSubjects } from "@/hooks/use-subject-limits";
import type { RateLimitScope } from "@/lib/model-rate-limits";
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

function OwnLine({ item }: { item: OwnSubject }) {
  const t = useTranslations("subjectLimits");
  const [name, more] = useNames(item);
  const href = settingsOf(item);
  const line = (
    <>
      <span className="min-w-0 flex-1">
        <span className="block font-medium break-all">{name}</span>
        {more && <span className="block text-xs break-all text-muted-foreground">{more}</span>}
      </span>
      <span className="flex shrink-0 flex-wrap justify-end gap-1">
        {item.total && <Badge variant="outline">{t("ownTotal")}</Badge>}
        {item.models > 0 && <Badge variant="outline">{t("ownModels", { count: item.models })}</Badge>}
      </span>
      {href && <ChevronRight className="size-4 shrink-0 text-muted-foreground" />}
    </>
  );
  const look = "flex items-center gap-3 px-3 py-2.5";
  return href ? (
    <Link href={href} className={`${look} hover:bg-muted/50`}>
      {line}
    </Link>
  ) : (
    <div className={look}>{line}</div>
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
          <p className="text-sm break-keep text-muted-foreground">{t("ownHint")}</p>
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
          <SubjectLimits path={`/api/admin/limits/defaults/${x}`} title={t(`default_${x}`)} hint={`${t(`defaultHint_${x}`)} ${t("besideOld")}`} />
          <OwnSubjects scope={x} />
        </TabsContent>
      ))}
    </Tabs>
  );
}
