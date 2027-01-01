"use client";

import { Suspense } from "react";
import { useTranslations } from "next-intl";

import { AdminPage } from "@/components/admin-page";
import { ModelBoard } from "@/components/model-board/board";
import { PageHead } from "@/components/page-head";
import { usePageTab } from "@/components/page-tabs";
import { RoutingGraph } from "@/components/routing-graph";
import { isUnknownAddress, useModelBoard } from "@/hooks/use-model-board";

const Loading = () => <div className="h-48 animate-pulse rounded-xl bg-muted" aria-busy="true" />;

function Board() {
  const t = useTranslations("modelBoard");
  const [wanted] = usePageTab(["board", "routes"], "board");
  const board = useModelBoard(wanted === "board");
  const tabs = isUnknownAddress(board.error) ? ["routes"] : ["board", "routes"];
  const tab = tabs.includes(wanted) ? wanted : "routes";
  return (
    <div className="space-y-5">
      <PageHead menu="routingGraph" tab={tab} tabs={tabs.map((id) => ({ id, label: t(`tab.${id}`), href: `/admin/models/topology?tab=${id}` }))} />
      {tab === "routes" ? <RoutingGraph /> : (
        <>
          {board.isError && <p role="alert">{board.error.message}</p>}
          {board.isPending && <Loading />}
          {board.data && <ModelBoard board={board.data} />}
        </>
      )}
    </div>
  );
}

export default function ModelBoardPage() {
  return <Suspense fallback={<Loading />}><AdminPage><Board /></AdminPage></Suspense>;
}
