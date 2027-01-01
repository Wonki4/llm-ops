"use client";
import { Suspense } from "react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { useTranslations } from "next-intl";
import { useModels } from "@/hooks/use-api";
import { useModelConnections } from "@/hooks/use-model-connections";
import { ModelUsers } from "@/components/access-group-users";
import { AdminTeamList } from "@/components/admin-team-list";
import { AdminPage } from "@/components/admin-page";
import { PageError, PageHead } from "@/components/page-head";
import { usePageTab } from "@/components/page-tabs";
import { ModelStatusHistorySection } from "@/components/model-status-history-section";
import { ModelCapacity } from "@/components/model-capacity";
import { ModelCatalogEditor } from "@/components/model-catalog-editor";
import { ModelConnectionList } from "@/components/model-connection-list";
import { ModelCostScheduleSection } from "@/components/model-cost-schedule-section";
import { ModelInputRules } from "@/components/model-input-rules";
import { formatModelPrice } from "@/lib/model-pricing";
import { accessGroupsOf } from "@/lib/access-groups";

const tabs = ["connections", "catalog", "pricing", "assignments", "capacity", "inputs"];
function Pricing({name}: {name:string}) {
  const t = useTranslations("portalModels");
  const query = useModelConnections(name);
  return <div className="space-y-6"><p className="text-sm text-muted-foreground">{t("pricingHint")}</p>
    {query.isError && <p role="alert">{query.error.message}</p>}
    {query.data?.map(c => <div key={c.id} className="rounded border p-4"><p className="font-mono text-sm">{c.id} · {c.model}</p>
      <div className="mt-2 flex flex-wrap gap-6">{["input_cost_per_token", "output_cost_per_token", "cache_read_input_token_cost"].map(k => <span key={k}>{t(k)}: {formatModelPrice(c.prices[k])}</span>)}</div></div>)}
    <ModelCostScheduleSection modelName={name} /></div>;
}
function ModelAssignments({name, groups}: {name:string; groups:string[]}) {
  const t = useTranslations("portalModels");
  return <div className="space-y-5"><p>{t("assignmentHint")}</p>
    <div><h2 className="font-semibold">{t("groups")}</h2>{groups.map(g => <Link className="mr-3 underline" key={g} href={`/admin/access-groups?group=${encodeURIComponent(g)}`}>{g}</Link>)}</div>
    <AdminTeamList modelName={name} />
    <ModelUsers model={name} />
  </div>;
}
function Detail() {
  const t = useTranslations("portalModels");
  const {modelName} = useParams<{modelName:string[]}>(); const name = modelName.join("/");
  const params = useSearchParams(); const [tab] = usePageTab(tabs, "connections");
  const query = useModels(); const model = query.data?.find(m => m.model_name === name);
  if (query.isPending) return <p aria-busy="true">{t("loading")}</p>;
  if (query.isError) return <PageError title={name} back={{menu: "adminModels"}} message={query.error.message} />;
  // A rule stays when its model is gone, and the pages of the models it calls lead here.
  if (!model) return <div className="space-y-6"><PageHead title={name} back={{menu: "adminModels"}} description={t("notFound")} />{tab === "inputs" && <ModelInputRules key={name} modelName={name} />}</div>;
  const base = `/admin/models/detail/${modelName.map(encodeURIComponent).join("/")}`;
  return <div className="space-y-6">
    <PageHead title={model.catalog?.display_name || name} back={{menu: "adminModels"}} description={<span className="font-mono">{name}</span>} tab={tab} tabs={tabs.map(id => {const q = new URLSearchParams(params.toString());q.set("tab",id);return {id,label:t(id),href:`${base}?${q}`};})} />
    {tab === "connections" && <ModelConnectionList modelName={name} />}
    {tab === "catalog" && (
      <div className="max-w-2xl space-y-6">
        <ModelCatalogEditor key={model.catalog?.updated_at || "new"} model={model} />
        <ModelStatusHistorySection key={model.catalog?.id ?? name} catalogId={model.catalog?.id} expandable />
      </div>
    )}
    {tab === "pricing" && <Pricing name={name} />}
    {tab === "assignments" && <ModelAssignments name={name} groups={accessGroupsOf(model)} />}
    {tab === "capacity" && <ModelCapacity key={name} modelName={name} />}
    {tab === "inputs" && <ModelInputRules key={name} modelName={name} />}
  </div>;
}
export default function Page() {return <AdminPage><Suspense><Detail /></Suspense></AdminPage>;}
