"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";

import { scopeKey } from "@/hooks/use-serving-access";
import { LegacyRedirect } from "@/components/legacy-redirect";
import { PageHead } from "@/components/page-head";
import { TeamRoutingGraph } from "@/components/routing-graph";
import { ServingRoleView, TeamScopeView } from "@/components/team-serving";

function TeamTopology() {
  const t = useTranslations("routingGraph");
  const scope = useSearchParams().toString();
  return <div className="space-y-5">
    <PageHead title={t("title")} back={{ menu: "servingHome", href: `/admin/serving${scope && `?${scope}`}` }} />
    <TeamScopeView>{scope => <TeamRoutingGraph key={scopeKey(scope)} scope={scope} />}</TeamScopeView>
  </div>;
}

/** Team members keep their scoped graph here; administrators moved to model management. */
export default function ServingTopologyPage() {
  return <Suspense fallback={<div className="h-48 animate-pulse rounded-xl bg-muted" />}>
    <ServingRoleView member={<TeamTopology />}>
      <LegacyRedirect href="/admin/models/topology" />
    </ServingRoleView>
  </Suspense>;
}
