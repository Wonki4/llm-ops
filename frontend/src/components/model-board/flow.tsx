"use client";

// A group: the names that are called, the models that answer, their deployments and the GPUs these hold.

import { useMemo, useRef, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";

import { Between } from "@/components/model-input-rules";
import { Details } from "@/components/model-board/details";
import { Lines } from "@/components/model-board/lines";
import { UnitNumbers, useUtil } from "@/components/model-board/usage";
import { Pods, ProblemLine, usePoolName } from "@/components/model-board/words";
import {
  busy, flowOf, pathOf, sum, unfoldedFor, type Board, type Group, type Model, type Opened, type Problem, type Unfolded, type Unit,
} from "@/lib/model-board";
import { cn } from "@/lib/utils";

/** Four columns where there is room, and one below the other where there is not. */
export const COLUMNS = "grid gap-y-3 @4xl:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_minmax(0,1.3fr)_minmax(0,1fr)] @4xl:gap-x-14";
const CELL = "relative w-full rounded-lg border bg-background px-3 py-2 text-left text-sm";

export type Shown = {
  board: Board; problems: Record<string, Problem[]>; term: string;
  opened: Opened | null; onOpen: (opened: Opened) => void;
};

function Column({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col justify-around gap-3">
      <p className="text-xs text-muted-foreground @4xl:hidden">{title}</p>
      {children}
    </div>
  );
}

export function Flow({ group, board, problems, term, opened, onOpen }: { group: Group } & Shown) {
  const t = useTranslations("modelBoard");
  const poolName = usePoolName();
  const util = useUtil();
  const box = useRef<HTMLDivElement>(null);
  const [unfolded, setUnfolded] = useState<Unfolded>({});
  const item = opened?.group === group.id ? opened.item : null;
  const path = useMemo(() => (item ? pathOf(group, item) : null), [group, item]);
  const flow = useMemo(() => {
    const wanted = unfoldedFor(group, item, term);
    return flowOf(group, {
      called: unfolded.called || wanted.called, models: unfolded.models || wanted.models, units: unfolded.units || wanted.units,
    });
  }, [group, item, term, unfolded]);
  const models = Object.fromEntries(group.models.map((model) => [model.name, model]));
  const nobody = !group.called.length && !group.models.length;

  /** What a click on a cell does, and how it looks while another path is chosen. A row of a rule is on it by itself. */
  const cell = (key: string, of: string, on = of) => ({
    type: "button" as const, "data-cell": key, "aria-expanded": item === of, onClick: () => onOpen({ item: of, group: group.id }),
    className: cn(CELL, "hover:border-foreground/40", path && (path.has(on) ? "border-foreground" : "text-muted-foreground"), item === of && "ring-2 ring-ring/50"),
  });
  const more = (kind: keyof Unfolded, items: string[], note?: ReactNode) => items.length > 0 && (
    <button type="button" data-cell={`more:${kind}`} aria-expanded={false} onClick={() => setUnfolded({ ...unfolded, [kind]: true })}
      className={cn(CELL, "border-dashed hover:border-foreground/40", path && items.some((of) => path.has(of)) ? "border-foreground" : "text-muted-foreground")}>
      {t("more", { count: items.length })}{note}
    </button>
  );
  const alerts = (of: string) => problems[of]?.map((problem, at) => <ProblemLine key={at} problem={problem} />);
  const folded = flow.more.units;

  return (
    <div className="space-y-4">
      <div ref={box} className={cn("relative", COLUMNS)}>
        <Lines box={box} lines={flow.lines} path={path} />
        {nobody ? (
          <p className="self-center text-sm text-muted-foreground @4xl:col-span-2">{t(group.units.some((unit) => problems[`unit:${unit.id}`]?.some(({ kind }) => kind === "no_name")) ? "nobodyCalls" : "modelNotKnown")}</p>
        ) : (
          <>
            {group.called.length ? (
              <Column title={t("called")}>
                {flow.called.map((called) => (
                  <button key={called.name} {...cell(`called:${called.name}`, `called:${called.name}`)}>
                    <span className="font-medium wrap-anywhere">{called.name}</span>
                    {alerts(`called:${called.name}`)}
                  </button>
                ))}
                {more("called", flow.more.called.map((called) => `called:${called.name}`))}
              </Column>
            ) : <div className="hidden @4xl:block" />}
            <Column title={t("models")}>
              {flow.stacks.map(({ key, called, kind, steps }) => (
                <div key={key} className="space-y-1">
                  {kind !== "all" && <p className="text-xs text-muted-foreground">{t(kind)}</p>}
                  <ol data-cell={key} aria-label={`${called}${kind === "all" ? "" : ` · ${t(kind)}`}`} className="relative rounded-lg border bg-background">
                    {steps.map((step) => {
                      const { className, ...rest } = cell(step.key, `model:${step.model}`, step.key);
                      return (
                        <li key={step.key}>
                          {models[step.model]
                            ? <button {...rest} className={cn(className, "border-transparent bg-transparent")}><ModelText model={models[step.model]} />{alerts(`model:${step.model}`)}</button>
                            : <Missing cell={step.key} name={step.model} />}
                          {step.up_to && <Between><p className="rounded-full border px-3 py-0.5 text-xs tabular-nums">{t("tokens", { count: step.up_to })}</p></Between>}
                        </li>
                      );
                    })}
                  </ol>
                </div>
              ))}
              {flow.models.map((model) => (
                <button key={model.name} {...cell(`model:${model.name}`, `model:${model.name}`)}>
                  <ModelText model={model} />
                  {alerts(`model:${model.name}`)}
                </button>
              ))}
              {flow.gone.map((name) => <Missing key={name} cell={`gone:${name}`} name={name} className="border-dashed" />)}
              {more("models", flow.more.models.map((model) => `model:${model.name}`))}
            </Column>
          </>
        )}
        {group.units.length > 0 && (
          <Column title={t("units")}>
            {flow.units.map((unit) => (
              <button key={unit.id} {...cell(`unit:${unit.id}`, `unit:${unit.id}`)}>
                <span className={cn("block", unit.late && "opacity-60")}><UnitText unit={unit} board={board} place={group.units.some((other) => other !== unit && other.name === unit.name)} /></span>
                {alerts(`unit:${unit.id}`)}
              </button>
            ))}
            {more("units", folded.map((unit) => `unit:${unit.id}`), folded.every((unit) => unit.ready !== null && unit.desired !== null) && (
              <span className="block text-xs tabular-nums">
                {t("pods", { ready: folded.reduce((all, unit) => all + unit.ready!, 0), desired: folded.reduce((all, unit) => all + unit.desired!, 0) })}
              </span>
            ))}
          </Column>
        )}
        {sum(group.gpus) > 0 && (
          <Column title={t("gpus")}>
            {board.pools.filter((pool) => group.gpus[pool.id]).map((pool) => (
              <button key={pool.id} {...cell(`pool:${pool.id}`, `pool:${pool.id}`)}>
                <span className={cn("flex flex-wrap items-baseline justify-between gap-x-3", pool.late && "opacity-60")}>
                  <span className="min-w-0 wrap-anywhere">{poolName(pool)}</span>
                  <span className="font-medium tabular-nums">{t("count", { count: group.gpus[pool.id] })}</span>
                  <span className="w-full text-xs tabular-nums text-muted-foreground">{util(busy(group.units, pool.id))}</span>
                </span>
              </button>
            ))}
          </Column>
        )}
      </div>
      {item && <Details key={item} item={item} group={group} board={board} problems={problems[item]} onOpen={onOpen} />}
    </div>
  );
}

function Missing({ cell, name, className }: { cell: string; name: string; className?: string }) {
  const t = useTranslations("modelBoard");
  return (
    <div data-cell={cell} className={cn("relative rounded-lg border bg-background px-3 py-2 text-sm", className ?? "border-transparent bg-transparent")}>
      <span className="wrap-anywhere">{name}</span>
      <span className="block text-xs text-muted-foreground">{t("notInLiteLLM")}</span>
    </div>
  );
}

function ModelText({ model }: { model: Model }) {
  const t = useTranslations("modelBoard");
  const next = [...new Set(model.fallbacks.flatMap((fallback) => fallback.to))];
  const notes = [
    ...model.providers,
    ...(model.unknown && !model.dead ? [t("unknownPlace")] : []),
    ...(model.same_address > 1 ? [t("sameAddress", { count: model.same_address })] : []),
    ...(next.length ? [t("ifFails", { models: next.join(", ") })] : []),
  ];
  return (
    <>
      <span className="font-medium wrap-anywhere">{model.name}</span>
      {notes.map((note) => <span key={note} className="block text-xs wrap-anywhere text-muted-foreground">{note}</span>)}
    </>
  );
}

/** `place`: another one in the group has the same name. */
function UnitText({ unit, board, place }: { unit: Unit; board: Board; place: boolean }) {
  const t = useTranslations("modelBoard");
  return (
    <span className="flex flex-wrap items-baseline justify-between gap-x-3">
      <span className="min-w-0 font-medium wrap-anywhere">{unit.name}</span>
      <Pods unit={unit} board={board} />
      {place && <span className="w-full text-xs text-muted-foreground">{unit.cluster ?? t("portalCluster")}</span>}
      <UnitNumbers unit={unit} />
      {unit.temporary && <span className="w-full text-xs text-muted-foreground">{t("temporary")}</span>}
    </span>
  );
}
