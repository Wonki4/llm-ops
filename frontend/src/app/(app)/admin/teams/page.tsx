"use client";
import { Suspense } from "react";
import { AdminPage } from "@/components/admin-page";
import { AdminTeamList } from "@/components/admin-team-list";
import { PageHead } from "@/components/page-head";
export default function Page(){return <AdminPage><div className="space-y-6"><PageHead menu="adminTeams" /><Suspense><AdminTeamList manageVisibility /></Suspense></div></AdminPage>;}
