"use client";

// A group: the names that are called, the models that answer, their deployments and the GPUs these hold.

import { useMemo, useRef, useState, type MouseEvent, type PointerEvent, type ReactNode } from "react";
import { useTranslations } from "next-intl";

import { Between } from "@/components/model-input-rules";
import { Details, DETAILS } from "@/components/model-board/details";
import { Lines } from "@/components/model-board/lines";
import { UnitNumbers, useUtil } from "@/components/model-board/usage";
import { FOCUS, Name, Pods, ProblemLine, usePlace, usePoolName } from "@/components/model-board/words";
import {
  apart, busyOn, flowOf, matching, outOfFold, pathOf, sum, type Board, type Group, type Model, type Opened, type Problem, type Unfolded, type Unit,
} from "@/lib/model-board";
import { cn } from "@/lib/utils";

/** Four columns where there is room, and one below the other where there is not. */
export const COLUMNS = "grid gap-y-3 @4xl:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_minmax(0,1.3fr)_minmax(0,1fr)] @4xl:gap-x-14";
const CELL = cn("relative w-full scroll-mt-6 scroll-mb-(--below) rounded-lg border bg-background px-3 py-2 text-left text-sm", FOCUS);

export type Shown = {
  board: Board; problems: Record<string, Problem[]>; term: string;
  opened: Opened | null;
  /** Of a cell: opens it, or closes it again. */
  onOpen: (opened: Opened, cell: Element) => void;
  /** Of a list or of the map: shows it wherever it is. */
  onShow: (opened: Opened) => void;
  onClose: (scroll: boolean) => void;
};

function Column({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div role="group" aria-label={title} className="flex min-w-0 flex-col justify-around gap-3">
      <p className="text-xs text-muted-foreground @4xl:hidden" aria-hidden>{title}</p>
      {children}
    </div>
  );
}

export function Flow({ group, board, problems, term, opened, onOpen, onShow, onClose }: { group: Group } & Shown) {
  const t = useTranslations("modelBoard");
  const poolName = usePoolName();
  const util = useUtil();
  const box = useRef<HTMLDivElement>(null);
  const [unfolded, setUnfolded] = useState<Unfolded>({});
  const item = opened?.group === group.id ? opened.item : null;
  const [near, setNear] = useState<string | null>(null); // under the mouse, or with the focus
  const path = useMemo(() => (item ? pathOf(group, item) : null), [group, item]);
  const hint = useMemo(() => (near && !item ? pathOf(group, near) : null), [group, item, near]);
  const [last, setLast] = useState(item); // stays out of its fold when it is closed: the focus is still on it
  if (item && item !== last) setLast(item);
  const flow = useMemo(() => flowOf(group, unfolded, new Set([
    ...outOfFold(group, item ? [item] : []), ...outOfFold(group, matching(group, term)), ...(last ? [last] : []),
  ])), [group, item, last, term, unfolded]);
  const models = Object.fromEntries(group.models.map((model) => [model.name, model]));
  const nobody = !group.called.length && !group.models.length;

  /** What a click on a cell does, and how it looks while another path is chosen. A row of a rule is on it by itself. */
  const cell = (key: string, of: string, on = of) => ({
    type: "button" as const, "data-cell": key, "aria-expanded": item === of, "aria-controls": item === of ? DETAILS : undefined,
    onClick: (event: MouseEvent) => onOpen({ item: of, group: group.id }, event.currentTarget),
    onPointerEnter: (event: PointerEvent) => event.pointerType === "mouse" && setNear(of), onPointerLeave: () => setNear(null),
    onFocus: () => setNear(of), onBlur: () => setNear(null),
    className: cn(CELL, "hover:border-foreground/40", hint?.has(on) && "border-foreground/60",
      path && (path.has(on) ? "border-foreground" : "text-muted-foreground"), item === of && "ring-2 ring-ring"),
  });
  /** One button that unfolds and folds again, so that the focus stays where it is. */
  const more = (kind: keyof Unfolded, items: string[], note?: ReactNode) => (items.length > 0 || unfolded[kind]) && (
    <button type="button" data-cell={unfolded[kind] ? undefined : `more:${kind}`} aria-expanded={!!unfolded[kind]} onClick={() => setUnfolded({ ...unfolded, [kind]: !unfolded[kind] })}
      className={cn(CELL, "border-dashed hover:border-foreground/40", items.some((of) => hint?.has(of)) && "border-foreground/60", items.some((of) => path?.has(of)) ? "border-foreground" : "text-muted-foreground")}>
      {unfolded[kind] ? t("fold") : <>{t("more", { count: items.length })}{note}</>}
    </button>
  );
  const alerts = (of: string) => problems[of]?.map((problem, at) => <ProblemLine key={at} problem={problem} />);
  const folded = flow.more.units;

  return (
    <div className="space-y-4">
      <div ref={box} className={cn("relative", COLUMNS)}>
        <Lines box={box} lines={flow.lines} path={path ?? hint} chosen={!!path} />
        {nobody ? (
          <p className="self-center text-sm text-muted-foreground @4xl:col-span-2">{t(group.units.some((unit) => problems[`unit:${unit.id}`]?.some(({ kind }) => kind === "no_name")) ? "nobodyCalls" : "modelNotKnown")}</p>
        ) : (
          <>
            {group.called.length ? (
              <Column title={t("called")}>
                {flow.called.map((called) => (
                  <button key={called.name} {...cell(`called:${called.name}`, `called:${called.name}`)}>
                    <Name of={called.name} term={term} />
                    {called.to && <span className="block text-xs text-muted-foreground @4xl:hidden">{t("detail.alias", { model: called.to })}</span>}
                    {alerts(`called:${called.name}`)}
                  </button>
                ))}
                {more("called", flow.more.called.map((called) => `called:${called.name}`))}
              </Column>
            ) : <p className="hidden self-center text-sm text-muted-foreground @4xl:block">{t("ownName")}</p>}
            <Column title={t("models")}>
              {flow.stacks.map(({ key, called, kind, steps }) => (
                <div key={key} className="space-y-1">
                  <p className={cn("text-xs wrap-anywhere text-muted-foreground", kind === "all" && "@4xl:hidden")}>
                    <span className="@4xl:hidden">{called}{kind !== "all" && " · "}</span>{kind !== "all" && t(kind)}
                  </p>
                  <ol data-cell={key} aria-label={`${called}${kind === "all" ? "" : ` · ${t(kind)}`}`} className="relative rounded-lg border bg-background">
                    {steps.map((step) => {
                      const { className, ...rest } = cell(step.key, `model:${step.model}`, step.key);
                      return (
                        <li key={step.key}>
                          {models[step.model]
                            ? <button {...rest} className={cn(className, "border-transparent bg-transparent")}><ModelText model={models[step.model]} term={term} />{alerts(`model:${step.model}`)}</button>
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
                  <ModelText model={model} term={term} />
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
                <span className={cn("block", unit.late && "text-muted-foreground")}><UnitText unit={unit} board={board} term={term} at={apart(group, unit)} /></span>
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
            {board.pools.filter((pool) => group.gpus[pool.id]).map((pool) => {
              const of = `pool:${pool.id}`, count = group.gpus[pool.id];
              const used = busyOn(group, pool.id, path?.has(of) ? path : null);
              return (
                <button key={pool.id} {...cell(of, of)}>
                  <span className={cn("flex flex-wrap items-baseline justify-between gap-x-3", pool.late && "text-muted-foreground")}>
                    <span className="min-w-0 wrap-anywhere">{poolName(pool)}</span>
                    <span className="font-medium tabular-nums">{used.held < count ? t("part", { part: used.held, count }) : t("count", { count })}</span>
                    <span className="w-full text-xs tabular-nums text-muted-foreground">{util(used)}</span>
                  </span>
                </button>
              );
            })}
          </Column>
        )}
      </div>
      {item && <Details key={item} item={item} group={group} board={board} problems={problems[item]} onShow={onShow} onClose={onClose} />}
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

function ModelText({ model, term }: { model: Model; term: string }) {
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
      <Name of={model.name} term={term} />
      {notes.map((note) => <span key={note} className="block text-xs wrap-anywhere text-muted-foreground">{note}</span>)}
    </>
  );
}

/** `at`: where it is, if another one in the group has the same name. */
function UnitText({ unit, board, term, at }: { unit: Unit; board: Board; term: string; at: ReturnType<typeof apart> }) {
  const t = useTranslations("modelBoard");
  const place = usePlace();
  return (
    <span className="flex flex-wrap items-baseline justify-between gap-x-3">
      <Name of={unit.name} term={term} />
      <Pods unit={unit} board={board} />
      {at && <span className="w-full text-xs wrap-anywhere text-muted-foreground">{place(at)}</span>}
      <UnitNumbers unit={unit} />
      {unit.temporary && <span className="w-full text-xs text-muted-foreground">{t("temporary")}</span>}
    </span>
  );
}
