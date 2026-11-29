"use client";

import { Suspense } from "react";

import { scopeKey } from "@/hooks/use-serving-access";
import { LegacyRedirect } from "@/components/legacy-redirect";
import { TeamRoutingGraph } from "@/components/routing-graph";
import { ServingRoleView, TeamScopeView } from "@/components/team-serving";

/** Team members keep their scoped graph here; administrators moved to model management. */
export default function ServingTopologyPage() {
  return <Suspense fallback={<div className="h-48 animate-pulse rounded-xl bg-muted" />}>
    <ServingRoleView member={<TeamScopeView>{scope => <TeamRoutingGraph key={scopeKey(scope)} scope={scope} />}</TeamScopeView>}>
      <LegacyRedirect href="/admin/models/topology" />
    </ServingRoleView>
  </Suspense>;
}
