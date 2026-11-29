"use client";

import { Suspense } from "react";

import { AdminPage } from "@/components/admin-page";
import { RoutingGraph } from "@/components/routing-graph";

export default function RoutingGraphPage() {
  return <Suspense fallback={<div className="h-48 animate-pulse rounded-xl bg-muted" />}>
    <AdminPage><RoutingGraph /></AdminPage>
  </Suspense>;
}
