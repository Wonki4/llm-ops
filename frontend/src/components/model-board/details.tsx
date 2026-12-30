"use client";

import { useEffect, useRef, type ReactNode } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { X } from "lucide-react";

import { GpuMap } from "@/components/model-board/gpu-map";
import { UnitUsage } from "@/components/model-board/usage";
import { FOCUS, Pods, ProblemLine, usePlace, usePoolName } from "@/components/model-board/words";
import { Button } from "@/components/ui/button";
import { modelPath } from "@/lib/input-rules";
import { apart, namesFor, pathOf, type Board, type Called, type Fallback, type Group, type Model, type Problem, type Unit } from "@/lib/model-board";
import type { Shown } from "@/components/model-board/flow";
import { cn } from "@/lib/utils";

export const DETAILS = "model-board-details"; // there is one at a time
const GAP = 16; // between the open cell and this

type Props = { item: string; group: Group | null; problems?: Problem[] } & Pick<Shown, "board" | "onShow" | "onClose">;

/** What there is to know of the cell that is open. In a group it stays at the lower edge of the screen, with the cell above it. */
export function Details({ item, group, board, problems, onShow, onClose }: Props) {
  const t = useTranslations("modelBoard");
  const poolName = usePoolName();
  const box = useRef<HTMLElement>(null);
  // Tells the cells around it how high it is, so that none is behind it when it is opened or has the focus.
  useEffect(() => {
    const panel = box.current, around = panel?.parentElement;
    if (!around) return;
    const measure = () => around.style.setProperty("--below", `${panel.offsetHeight + GAP}px`);
    measure();
    const sizes = new ResizeObserver(measure);
    sizes.observe(panel);
    return () => {
      sizes.disconnect();
      around.style.removeProperty("--below");
    };
  }, []);

  const at = item.indexOf(":");
  const [kind, key] = [item.slice(0, at), item.slice(at + 1)];
  const pool = kind === "pool" && board.pools.find((one) => one.id === key);
  const unit = kind === "unit" && group?.units.find((one) => one.id === key);
  const model = kind === "model" && group?.models.find((one) => one.name === key);
  const called = kind === "called" && group?.called.find((one) => one.name === key);
  const name = pool ? poolName(pool) : unit ? unit.name : key;
  return (
    <section ref={box} id={DETAILS} tabIndex={-1} aria-label={t("details", { name })}
      className={cn("scroll-my-6 rounded-lg border border-foreground/40 bg-card", FOCUS, group && "sticky -bottom-2 z-10 max-h-[45dvh] overflow-y-auto shadow-lg md:-bottom-5")}>
      <div className="sticky top-0 z-10 flex items-start justify-between gap-3 rounded-t-lg bg-card py-2 pr-2 pl-4">
        <p className="min-w-0 py-1 text-sm font-medium wrap-anywhere">
          {name}{pool && <span className="font-normal tabular-nums text-muted-foreground"> {t("gpuCount", { count: pool.total ?? pool.used })}</span>}
        </p>
        <Button variant="ghost" size="icon" className="size-7 shrink-0" aria-label={t("close")} onClick={(event) => onClose(event.detail === 0)}><X /></Button>
      </div>
      <div className="space-y-3 px-4 pb-4">
        {pool && <GpuMap board={board} pool={pool} group={group} onShow={onShow} />}
        {problems?.map((problem, n) => <ProblemLine key={n} problem={problem} />)}
        {unit && <UnitDetails unit={unit} group={group!} board={board} />}
        {model && <ModelDetails model={model} group={group!} everyone={board.fallbacks_for_all} />}
        {called && <CalledDetails called={called} group={group!} />}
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

/** The models or the deployments on the path of an item. */
function OnPath({ of, item, group }: { of: "models" | "units"; item: string; group: Group }) {
  const t = useTranslations("modelBoard");
  const place = usePlace();
  const path = pathOf(group, item);
  const nameOf = (unit: Unit) => {
    const at = apart(group, unit);
    return at ? `${unit.name} (${place(at)})` : unit.name;
  };
  const names = of === "models" ? group.models.map(({ name }) => name).filter((name) => path.has(`model:${name}`))
    : group.units.filter(({ id }) => path.has(`unit:${id}`)).map(nameOf);
  return names.length > 0 && <Fact name={t(of)}>{names.join(", ")}</Fact>;
}

function CalledDetails({ called, group }: { called: Called; group: Group }) {
  const t = useTranslations("modelBoard.detail");
  const item = `called:${called.name}`;
  return (
    <>
      <p className="text-sm">{called.to ? t("alias", { model: called.to }) : t("rule")}</p>
      <Facts>
        <OnPath of="models" item={item} group={group} />
        <OnPath of="units" item={item} group={group} />
        <Fallbacks of={called.fallbacks} />
      </Facts>
      {!called.to && <Links><Link href={modelPath(called.name, "inputs")}>{t("openRule")}</Link></Links>}
    </>
  );
}

function ModelDetails({ model, group, everyone }: { model: Model; group: Group; everyone: Fallback[] }) {
  const t = useTranslations("modelBoard.detail");
  const from = group.called.filter((c) => c.name !== model.name && (c.to === model.name || [...(c.text ?? []), ...(c.media ?? [])].some((step) => step.model === model.name)));
  return (
    <>
      <Facts>
        {from.length > 0 && <Fact name={t("calledBy")}>{from.map((c) => c.name).join(", ")}</Fact>}
        <OnPath of="units" item={`model:${model.name}`} group={group} />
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

function UnitDetails({ unit, group, board }: { unit: Unit; group: Group; board: Board }) {
  const t = useTranslations("modelBoard.detail");
  const tb = useTranslations("modelBoard");
  const poolName = usePoolName();
  const item = `unit:${unit.id}`, names = namesFor(group, item);
  const pods = unit.troubles.flatMap((trouble) => trouble.pods);
  const unnamed = unit.troubles.reduce((all, trouble) => all + trouble.count, 0) - pods.length;
  const routes = new URLSearchParams({ tab: "routes", cluster: unit.cluster_id, ns: unit.ns });
  return (
    <div className="flex flex-wrap items-start gap-x-12 gap-y-4">
      <div className="min-w-0 max-w-xl grow basis-72 space-y-3">
        <Facts>
          {names.length > 0 && <Fact name={tb("called")}>{names.join(", ")}</Fact>}
          <OnPath of="models" item={item} group={group} />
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
        <Links>
          {unit.deployment_id && <Link href={`/admin/deployments/${unit.deployment_id}`}>{t("openDeployment")}</Link>}
          <Link href={`/admin/models/topology?${routes}`}>{t("openRoutes")}</Link>
        </Links>
      </div>
      <UnitUsage unit={unit} board={board} />
    </div>
  );
}
