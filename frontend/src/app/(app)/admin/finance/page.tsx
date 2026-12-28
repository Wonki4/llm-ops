"use client";

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";

import { AdminPage } from "@/components/admin-page";
import { BudgetManagement } from "@/components/budgets-management";
import { DefaultLimits } from "@/components/default-limits";
import { PageTabs, usePageTab } from "@/components/page-tabs";
import { UsageManagement } from "@/components/usage-management";

const TABS = ["limits", "usage", "budget"] as const;

function Finance() {
  const t = useTranslations("portalPolicies");
  const params = useSearchParams();
  const [tab] = usePageTab(TABS, "limits");
  const href = (id: string) => {
    const q = new URLSearchParams(params.toString());
    q.set("tab", id);
    return `?${q}`;
  };
  return (
    <div className="space-y-6">
      <PageTabs label={t("finance")} active={tab} tabs={TABS.map((id) => ({ id, label: t(id), href: href(id) }))} />
      {tab === "limits" ? (
        <div className="max-w-5xl space-y-6">
          <h1 className="text-2xl font-bold">{t("limits")}</h1>
          <DefaultLimits />
        </div>
      ) : tab === "usage" ? (
        <UsageManagement />
      ) : (
        <BudgetManagement />
      )}
    </div>
  );
}

export default function Page() {
  return (
    <AdminPage>
      <Suspense>
        <Finance />
      </Suspense>
    </AdminPage>
  );
}
