"use client";

import { Suspense } from "react";

import { LegacyRedirect } from "@/components/legacy-redirect";
import { ServingRoleView, TeamServingHome } from "@/components/team-serving";

/** Team members land on their scoped servings here; administrators use the deployment list. */
export default function ServingHomePage() {
  return (
    <Suspense fallback={<div className="h-64 animate-pulse rounded-lg bg-muted" />}>
      <ServingRoleView member={<TeamServingHome />}><LegacyRedirect href="/admin/deployments" /></ServingRoleView>
    </Suspense>
  );
}
