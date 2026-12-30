"use client";

import { useEffect, useRef, type ReactNode } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { X } from "lucide-react";

import { GpuMap } from "@/components/model-board/gpu-map";
import { UnitUsage } from "@/components/model-board/usage";
import { Pods, ProblemLine, usePoolName } from "@/components/model-board/words";
import { Button } from "@/components/ui/button";
import { modelPath } from "@/lib/input-rules";
import type { Board, Called, Fallback, Group, Model, Opened, Problem, Unit } from "@/lib/model-board";

type Props = { item: string; group: Group | null; board: Board; problems?: Problem[]; onOpen: (opened: Opened) => void };

/** What there is to know of the cell that is open. */
export function Details({ item, group, board, problems, onOpen }: Props) {
  const t = useTranslations("modelBoard");
  const box = useRef<HTMLElement>(null);
  // It may be opened from the list at the top or by an address.
  useEffect(() => {
    box.current?.scrollIntoView({ block: "nearest" }); // a promise in new browsers, which an effect must not return
  }, []);

  const at = item.indexOf(":");
  const [kind, key] = [item.slice(0, at), item.slice(at + 1)];
  const pool = kind === "pool" && board.pools.find((one) => one.id === key);
  const unit = kind === "unit" && group?.units.find((one) => one.id === key);
  const model = kind === "model" && group?.models.find((one) => one.name === key);
  const called = kind === "called" && group?.called.find((one) => one.name === key);
  return (
    <section ref={box} aria-label={t("details")} className="relative scroll-my-6 rounded-lg border bg-muted/40 p-4">
      <Button variant="ghost" size="icon" className="absolute right-2 top-2 size-7" aria-label={t("close")} onClick={() => onOpen({ item, group: group?.id ?? null })}><X /></Button>
      <div className="space-y-3">
        {pool ? <GpuMap board={board} pool={pool} group={group} onOpen={onOpen} /> : <p className="pr-8 text-sm font-medium wrap-anywhere">{unit ? unit.name : key}</p>}
        {problems?.map((problem, n) => <ProblemLine key={n} problem={problem} />)}
        {unit && <UnitDetails unit={unit} board={board} />}
        {model && <ModelDetails model={model} called={group!.called} everyone={board.fallbacks_for_all} />}
        {called && <CalledDetails called={called} />}
      </div>
    </section>
  );
}

function Facts({ children }: { children: ReactNode }) {
  return <dl className="grid gap-x-6 gap-y-2 text-sm @xl:grid-cols-[max-content_minmax(0,1fr)]">{children}</dl>;
}

function Fact({ name, children }: { name: string; children: ReactNode }) {
  return <><dt className="text-muted-foreground -mb-1.5 text-xs @xl:mb-0 @xl:text-sm">{name}</dt><dd className="min-w-0 wrap-anywhere">{children}</dd></>;
}

const Links = ({ children }: { children: ReactNode }) => <p className="flex flex-wrap gap-x-4 gap-y-1 text-sm [&_a]:underline">{children}</p>;

function Fallbacks({ of, everyone = [] }: { of: Fallback[]; everyone?: Fallback[] }) {
  const t = useTranslations("modelBoard.detail");
  if (!of.length && !everyone.length) return null;
  return (
    <Fact name={t("fallbacks")}>
      <ul>
        {of.map(({ kind, to }, n) => <li key={n}>{t(`fallback.${kind}`)} {to.join(", ")}</li>)}
        {everyone.map(({ kind, to }, n) => <li key={`all ${n}`}>{t(`fallback.${kind}`)} {to.join(", ")} <span className="text-muted-foreground">({t("everyone")})</span></li>)}
      </ul>
    </Fact>
  );
}

function CalledDetails({ called }: { called: Called }) {
  const t = useTranslations("modelBoard.detail");
  return (
    <>
      <p className="text-sm">{called.to ? t("alias", { model: called.to }) : t("rule")}</p>
      {called.fallbacks.length > 0 && <Facts><Fallbacks of={called.fallbacks} /></Facts>}
      {!called.to && <Links><Link href={modelPath(called.name, "inputs")}>{t("openRule")}</Link></Links>}
    </>
  );
}

function ModelDetails({ model, called, everyone }: { model: Model; called: Called[]; everyone: Fallback[] }) {
  const t = useTranslations("modelBoard.detail");
  const from = called.filter((c) => c.name !== model.name && (c.to === model.name || [...(c.text ?? []), ...(c.media ?? [])].some((step) => step.model === model.name)));
  return (
    <>
      <Facts>
        {from.length > 0 && <Fact name={t("calledBy")}>{from.map((c) => c.name).join(", ")}</Fact>}
        <Fallbacks of={model.fallbacks} everyone={everyone} />
        {model.addresses.length > 0 && <Fact name={t("addresses")}>{model.addresses.map((address) => <span key={address} className="block">{address}</span>)}</Fact>}
      </Facts>
      {model.listed && (
        <Links>
          <Link href={modelPath(model.name, "connections")}>{t("openModel")}</Link>
          <Link href={modelPath(model.name, "inputs")}>{t("openRule")}</Link>
        </Links>
      )}
    </>
  );
}

function UnitDetails({ unit, board }: { unit: Unit; board: Board }) {
  const t = useTranslations("modelBoard.detail");
  const tb = useTranslations("modelBoard");
  const poolName = usePoolName();
  const pods = unit.troubles.flatMap((trouble) => trouble.pods);
  const unnamed = unit.troubles.reduce((all, trouble) => all + trouble.count, 0) - pods.length;
  const routes = new URLSearchParams({ tab: "routes", cluster: unit.cluster_id, ns: unit.ns });
  return (
    <>
      <Facts>
        <Fact name={t("place")}>{unit.cluster ?? tb("portalCluster")} / {unit.ns}</Fact>
        {unit.roles.length ? unit.roles.map((role) => (
          <Fact key={role.role} name={role.role === "prefill" ? "Prefill" : "Decode"}>
            {role.desired === null ? tb("podsReady", { ready: role.ready }) : tb("pods", { ready: role.ready, desired: role.desired })}
            {role.per_pod > 0 && ` · ${t("perPod", { count: role.per_pod })}`}
          </Fact>
        )) : (
          <Fact name="Pod"><Pods unit={unit} board={board} />{unit.per_pod > 0 && ` · ${t("perPod", { count: unit.per_pod })}`}</Fact>
        )}
        {board.pools.filter((pool) => unit.gpus[pool.id]).map((pool) => <Fact key={pool.id} name={poolName(pool)}>{tb("gpuCount", { count: unit.gpus[pool.id] })}</Fact>)}
        {pods.length > 0 && (
          <Fact name={t("troubled")}>
            <ul className="space-y-1">
              {pods.map((pod) => <li key={pod.name}><span className="font-mono text-xs">{pod.name}</span><span className="block text-xs text-muted-foreground">{pod.message}</span></li>)}
              {unnamed > 0 && <li className="text-xs text-muted-foreground">{tb("more", { count: unnamed })}</li>}
            </ul>
          </Fact>
        )}
      </Facts>
      <UnitUsage unit={unit} board={board} />
      <Links>
        {unit.deployment_id && <Link href={`/admin/deployments/${unit.deployment_id}`}>{t("openDeployment")}</Link>}
        <Link href={`/admin/models/topology?${routes}`}>{t("openRoutes")}</Link>
      </Links>
    </>
  );
}
