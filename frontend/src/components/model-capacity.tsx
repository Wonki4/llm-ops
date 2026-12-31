"use client";

// What one model can take a minute: as measured, as its use shows, and as a super admin sets it.
// Where one deployment is behind the model, everything is for one of its replicas, and one line shows
// what all that run now take together. Nothing refuses a request because of it yet.

import { useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";

import { Note } from "@/components/subject-limits";
import { Button } from "@/components/ui/button";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useDebounced } from "@/hooks/use-debounced";
import { useModelCapacity, useSaveCapacity, useWhatIf } from "@/hooks/use-model-capacity";
import { parseServerDate } from "@/lib/format";
import { useLocaleTag } from "@/lib/locale";
import {
  about, badCells, barsOf, basisMessage, chartTop, draftOf, isSaved, limitsOf, nothingBecause, PERIODS, RATES, sameBasis, sameLimits, share, startOf, TARGETS, totalOf, whatIfPath, wholePercent,
  type Bar, type Basis, type Draft, type ModelCapacity as Capacity, type Rate, type Rates, type Shape,
} from "@/lib/model-capacity";
import { cn } from "@/lib/utils";

const HOUR = 3_600_000;
/** Fewer minutes than this do not tell that the server never was slow. */
const ENOUGH_MINUTES = 60;

/** "12월 25일 14:00" */
function useMoment() {
  const tag = useLocaleTag();
  return (at: number) => new Date(at).toLocaleString(tag, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
}

/**
 * One line of the table. Without numbers its note takes all of it. Where the table is narrow, on a phone or beside
 * the menu, a line is a list of its cells, each with the name of its column.
 */
function Line({ title, note, values, action }: { title: string; note: React.ReactNode; values?: Record<Rate, React.ReactNode>; action?: React.ReactNode }) {
  const t = useTranslations("modelCapacity");
  return (
    <TableRow className="hover:bg-transparent @max-3xl:block @max-3xl:py-2">
      <TableCell colSpan={values ? 1 : 5} className="space-y-0.5 align-top whitespace-normal @max-3xl:block @max-3xl:py-1">
        <p className="font-medium">{title}</p>
        {note}
      </TableCell>
      {values && (
        <>
          {RATES.map((rate) => (
            <TableCell
              key={rate}
              data-label={t(rate)}
              className="text-right align-top tabular-nums @max-3xl:flex @max-3xl:items-start @max-3xl:justify-between @max-3xl:gap-3 @max-3xl:py-1 @max-3xl:before:text-muted-foreground @max-3xl:before:content-[attr(data-label)]"
            >
              {values[rate]}
            </TableCell>
          ))}
          <TableCell className="w-0 text-right align-top @max-3xl:flex @max-3xl:w-auto @max-3xl:justify-end @max-3xl:py-1">{action}</TableCell>
        </>
      )}
    </TableRow>
  );
}

const shown = (rates: Rates, without = "-") => Object.fromEntries(RATES.map((rate) => [rate, rates[rate]?.toLocaleString() ?? without])) as Record<Rate, string>;

/** Requests of another length get another value from the same server, so each value says what its requests were like. */
function ShapeNote({ shape }: { shape: Shape | null }) {
  const t = useTranslations("modelCapacity");
  const tag = useLocaleTag();
  if (!shape) return null;
  const { input_tokens: input, output_tokens: output, cached } = shape;
  return (
    <Note>
      {t("shape", { input: input.toLocaleString(), output: output.toLocaleString() })}
      {cached !== null && ` · ${cached ? t("shapeCached", { share: wholePercent(cached).toLocaleString(tag, { style: "percent" }) }) : t("nothingCached")}`}
    </Note>
  );
}

function MeasuredLine({ found, fill }: { found: Capacity; fill: (rates: Rates) => void }) {
  const t = useTranslations("modelCapacity");
  const tag = useLocaleTag();
  const { measured } = found;
  if (!measured) return <Line title={t("measured")} note={<Note>{t(found.names_known ? "notMeasured" : "measuredUnknown")}</Note>} />;
  return (
    <Line
      title={t("measured")}
      note={
        <>
          <Note>
            {t("measuredHint")} ·{" "}
            <Link className="underline" href={`/admin/benchmarks/${measured.run_id}`}>
              {t("openRun")}
            </Link>
          </Note>
          <ShapeNote shape={measured.shape} />
          {measured.input_unknown === "replayed" && <Note>{t("inputReplayed")}</Note>}
          {measured.input_unknown === "cached" && <Note>{t("inputAllCached")}</Note>}
          {!measured.input_unknown && measured.cached_from === "load" && !!measured.shape?.cached && <Note>{t("cachedFromLoad")}</Note>}
          {measured.input_times && (
            <p className="text-xs font-medium break-keep">
              {measured.input_times > 1 ? t("inputLonger", { times: measured.input_times.toLocaleString(tag, { maximumFractionDigits: 1 }) }) : t("inputShorter")}
            </p>
          )}
        </>
      }
      values={shown(measured.rates)}
      action={
        <Button type="button" size="sm" variant="outline" aria-label={t("fillMeasured")} onClick={() => fill(measured.rates)}>
          {t("fill")}
        </Button>
      }
    />
  );
}

/** Numbers are offered only where the records show what the servers can take. Otherwise it says why they do not. */
function RecordedLine({ found, fill }: { found: Capacity; fill: (rates: Rates) => void }) {
  const t = useTranslations("modelCapacity");
  const moment = useMoment();
  const { state, met, rates, gap, shape } = found.recorded;
  const note = {
    none: () => t(nothingBecause(found), { time: found.since ? moment(parseServerDate(found.since).getTime()) : "" }),
    few_records: () => t("fewRecords", { met }),
    mostly_slow: () => t("mostlySlow"),
    other_cause: () => t("otherCause", { rpm: rates?.rpm?.toLocaleString() ?? "" }),
    never_busy: () => t("neverBusy", { rpm: rates?.rpm?.toLocaleString() ?? "" }),
    gap: () => gap && t("gap", { rate: t(gap.rate), held: gap.held.toLocaleString(), slow: gap.slow_at.toLocaleString() }),
    proposed: () => t("proposedHint"),
  }[state]();
  return (
    <Line
      title={t("recorded")}
      note={
        <>
          <Note>{note}</Note>
          {rates && <ShapeNote shape={shape} />}
        </>
      }
      values={rates ? shown(rates) : undefined}
      action={
        state === "proposed" &&
        rates && (
          <Button type="button" size="sm" variant="outline" aria-label={t("fillRecorded")} onClick={() => fill(rates)}>
            {t("fill")}
          </Button>
        )
      }
    />
  );
}

/** What all replicas that run now take with the value for one of them. */
function TotalLine({ found, limits }: { found: Capacity; limits: Rates | null }) {
  const t = useTranslations("modelCapacity");
  const { deployment, running } = found;
  if (!deployment || running === null) return null;
  const { ready } = deployment;
  const none = Object.values(ready).every((count) => !count);
  const note = () => {
    if (none) return t("noneRunning");
    if ("aggregated" in ready) return t("replicasRunning", { count: ready.aggregated });
    return running ? t("poolsRunning", { ...ready, sets: running.toLocaleString(undefined, { maximumFractionDigits: 2 }) }) : t("onePoolRunning", ready);
  };
  const some = running > 0 && RATES.some((rate) => limits?.[rate]);
  return <Line title={t("total")} note={<Note>{note()}</Note>} values={some ? shown(totalOf(limits, running), t("noLimit")) : undefined} />;
}

function WhatIfText({ path, days }: { path: string | null; days: number }) {
  const t = useTranslations("modelCapacity");
  const tag = useLocaleTag();
  const settled = useDebounced(path, 300);
  const { data, error, isPlaceholderData } = useWhatIf(settled);
  if (!path) return <p className="text-sm text-muted-foreground">{t("whatIfEmpty")}</p>;
  if (error) return <p role="alert" className="text-sm text-destructive">{error.message}</p>;
  const requests = data?.requests.toLocaleString() ?? "";
  return (
    <div aria-live="polite" className={cn("space-y-1 text-sm break-keep", (path !== settled || isPlaceholderData) && "opacity-60")}>
      <p className="font-medium">{t("whatIfTitle", { days })}</p>
      {data ? (
        <>
          <p>
            {data.refused
              ? t("refused", { requests, refused: about(data.refused).toLocaleString(), share: share(data.refused, data.requests).toLocaleString(tag, { style: "percent", maximumFractionDigits: 1 }) })
              : t("refusedNone", { requests })}
          </p>
          <p>{data.spells ? t("spells", { spells: data.spells, over: data.over }) : t(data.judged < ENOUGH_MINUTES ? "spellsUnknown" : "spellsNone", { judged: data.judged })}</p>
        </>
      ) : (
        <p className="text-muted-foreground">{t("loading")}</p>
      )}
    </div>
  );
}

/** Gray and teal are hard to tell apart for some, so the legend and the line under the chart say it too. */
const KINDS = [
  { slow: false, name: "held", bar: "fill-teal-600", key: "bg-teal-600" },
  { slow: true, name: "slow", bar: "fill-orange-700 dark:fill-orange-600", key: "bg-orange-700 dark:bg-orange-600" },
  { slow: null, name: "unknown", bar: "fill-neutral-400", key: "bg-neutral-400" },
] as const;

/** Bars of an hour, as one shape. The drawing is 1000 by 1000 and stretched to the place it gets. */
const outline = (bars: Bar[], top: number) =>
  bars.map(({ x, width, value }) => `M${(1000 * (x + 0.1 * width)).toFixed(2)},1000V${(1000 * (1 - value / top)).toFixed(1)}h${(800 * width).toFixed(2)}V1000z`).join("");

function BusyChart({ found, until, limits }: { found: Capacity; until: number; limits: Rates | null }) {
  const t = useTranslations("modelCapacity");
  const tag = useLocaleTag();
  const moment = useMoment();
  const [chosen, setRate] = useState<Rate>("rpm");
  const rates = RATES.filter((id) => id !== "input_tpm" || found.input_known);
  const rate = rates.includes(chosen) ? chosen : "rpm";
  const [at, setAt] = useState<number | null>(null);

  const start = until - found.days * 24 * HOUR;
  const bars = barsOf(found.hours, rate, start, until);
  const limit = limits?.[rate] ?? null;
  const top = chartTop(bars, limit);
  const place = (value: number) => `${100 * (1 - value / top)}%`;
  const compact = (value: number) => value.toLocaleString(tag, top < 10_000 ? undefined : { notation: "compact" });
  const day = (time: number) => new Date(time).toLocaleString(tag, found.days === 1 ? { hour: "2-digit", minute: "2-digit", hourCycle: "h23" } : { month: "short", day: "numeric" });

  const kinds = KINDS.map((kind) => ({ ...kind, bars: bars.filter((bar) => bar.slow === kind.slow) })).filter((kind) => kind.bars.length > 0);
  const index = bars.findIndex((bar) => bar.at === at);
  const active = bars[index];
  const reading = active && `${moment(active.at)} · ${active.value.toLocaleString()} ${t(rate)} · ${t(KINDS.find((kind) => kind.slow === active.slow)?.name ?? "unknown")}`;
  const pointAt = (e: React.PointerEvent) => {
    const { left, width } = e.currentTarget.getBoundingClientRect();
    const x = (e.clientX - left) / width;
    const away = (bar: Bar) => Math.abs(bar.x + bar.width / 2 - x);
    setAt(bars.reduce((nearest, bar) => (away(bar) < away(nearest) ? bar : nearest)).at);
  };
  const step = (e: React.KeyboardEvent) => {
    const from = index < 0 ? bars.length - 1 : index;
    const next = { ArrowLeft: from - 1, ArrowRight: from + 1, Home: 0, End: bars.length - 1 }[e.key];
    if (next === undefined) return;
    e.preventDefault();
    setAt(bars[Math.max(0, Math.min(bars.length - 1, next))].at);
  };

  return (
    <figure className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <figcaption className="text-sm font-medium">
          {t("chartTitle")} <span className="font-normal text-muted-foreground">· {t(...basisMessage(found.basis))}</span>
        </figcaption>
        <div role="group" aria-label={t("chartRate")} className="inline-flex flex-wrap gap-1 rounded-md border p-1 text-xs">
          {rates.map((id) => (
            <button
              key={id}
              type="button"
              aria-pressed={rate === id}
              onClick={() => setRate(id)}
              className="rounded px-2.5 py-1 font-medium text-muted-foreground hover:bg-muted focus-visible:outline-ring aria-pressed:bg-secondary aria-pressed:text-foreground"
            >
              {t(id)}
            </button>
          ))}
        </div>
      </div>
      <div className="relative ms-12 h-44">
        {[top, top / 2, 0].map((value) => (
          <div key={value} aria-hidden="true" className="absolute inset-x-0 border-t border-border" style={{ top: place(value) }}>
            <span className="absolute end-full me-1.5 -translate-y-1/2 text-[10px] whitespace-nowrap text-muted-foreground tabular-nums">{compact(value)}</span>
          </div>
        ))}
        <svg aria-hidden="true" viewBox="0 0 1000 1000" preserveAspectRatio="none" className="absolute inset-0 size-full">
          {kinds.map((kind) => (
            <path key={kind.name} d={outline(kind.bars, top)} className={kind.bar} />
          ))}
        </svg>
        {limit !== null && (
          <div aria-hidden="true" className="pointer-events-none absolute inset-x-0 border-t-[1.5px] border-dashed border-foreground/70" style={{ top: place(limit) }}>
            <span className={cn("absolute end-0 rounded bg-background/85 px-1 text-[10px] font-medium tabular-nums", limit > 0.85 * top ? "top-0.5" : "bottom-0.5")}>
              {t("chosen")} {limit.toLocaleString()}
            </span>
          </div>
        )}
        <div
          role="slider"
          tabIndex={0}
          aria-label={t("chartLabel", { rate: t(rate) })}
          aria-valuemin={0}
          aria-valuemax={bars.length - 1}
          aria-valuenow={index < 0 ? bars.length - 1 : index}
          aria-valuetext={reading ?? t("chartHint")}
          className="absolute inset-0 cursor-crosshair touch-pan-y rounded-sm focus-visible:outline-2 focus-visible:outline-ring"
          onPointerMove={pointAt}
          onPointerDown={pointAt}
          onPointerLeave={(e) => e.pointerType !== "touch" && setAt(null)}
          onBlur={() => setAt(null)}
          onKeyDown={step}
        >
          {active && <div aria-hidden="true" className="pointer-events-none absolute inset-y-0 border-s border-foreground/60" style={{ left: `${100 * (active.x + active.width / 2)}%` }} />}
        </div>
      </div>
      <div aria-hidden="true" className="ms-12 flex justify-between text-[10px] text-muted-foreground tabular-nums">
        {[start, (start + until) / 2, until].map((time) => (
          <span key={time}>{day(time)}</span>
        ))}
      </div>
      <div className="ms-12 flex flex-wrap gap-x-4 gap-y-1 text-xs">
        {kinds.map((kind) => (
          <span key={kind.name} className="flex items-center gap-1.5">
            <i aria-hidden="true" className={cn("size-2.5 rounded-xs", kind.key)} />
            {t(kind.name)}
          </span>
        ))}
        <span className={cn("break-keep tabular-nums sm:ms-auto", active ? "font-medium" : "text-muted-foreground")}>{reading ?? t("chartHint")}</span>
      </div>
    </figure>
  );
}

function Values({ found, target, days, typed, setTyped, model }: { found: Capacity; target: number; days: number; typed: Draft | null; setTyped: (draft: Draft | null) => void; model: string }) {
  const t = useTranslations("modelCapacity");
  const moment = useMoment();
  const save = useSaveCapacity(model);
  const { stored, until, basis } = found;
  const deployment = found.deployment?.id ?? null;
  const start = startOf(found);
  const draft = typed ?? draftOf(start);
  const bad = badCells(draft);
  const limits = limitsOf(draft);
  const same = isSaved(limits, target, stored, basis, deployment);
  const [kind, counts] = basisMessage(basis);
  // While a cell is no number, the sentences and the line stay at the last values that were.
  const [lastLimits, setLastLimits] = useState(limits);
  if (limits && !sameLimits(limits, lastLimits)) setLastLimits(limits);
  const seen = limits ?? lastLimits;

  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!limits || same || !found.names_known || save.isPending) return;
    save.mutate(
      { ...limits, first_token: target, deployment, basis },
      {
        onSuccess: () => {
          setTyped(null);
          toast.success(t("saved"));
        },
        onError: (error) => toast.error(error.message),
      },
    );
  }

  return (
    <>
      <form onSubmit={submit} noValidate className="space-y-2">
        <div className="@container rounded-lg border">
          <p className="border-b p-2 text-sm font-medium break-keep @3xl:hidden">{t(kind, counts)}</p>
          <Table className="@max-3xl:block">
            <TableHeader className="@max-3xl:hidden">
              <TableRow>
                <TableHead>{t(kind, counts)}</TableHead>
                {RATES.map((rate) => (
                  <TableHead key={rate} className="text-right">
                    {t(rate)}
                  </TableHead>
                ))}
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody className="@max-3xl:block">
              <MeasuredLine found={found} fill={(rates) => setTyped(draftOf(rates))} />
              <RecordedLine found={found} fill={(rates) => setTyped(draftOf(rates))} />
              <Line
                title={t("chosen")}
                note={
                  <>
                    <Note>{t("emptyHint")}</Note>
                    {stored && <Note>{t("savedBy", { time: moment(parseServerDate(stored.updated_at).getTime()), user: stored.updated_by ?? "-", seconds: stored.first_token })}</Note>}
                    {stored && !start && (
                      <p className="text-xs font-medium break-keep">
                        {t("savedForOther", {
                          saved: t(...basisMessage(stored.basis)),
                          values: RATES.flatMap((rate) => (stored[rate] ? [`${stored[rate].toLocaleString()} ${t(rate)}`] : [])).join(", "),
                          kind,
                          basis: t(kind, counts),
                        })}
                      </p>
                    )}
                    {start && start.deployment_id !== deployment && <p className="text-xs font-medium break-keep">{t("otherDeployment")}</p>}
                    {stored && !stored.everywhere && <Note>{t("notEverywhere")}</Note>}
                  </>
                }
                values={
                  Object.fromEntries(
                    RATES.map((rate) => [
                      rate,
                      <Input
                        key={rate}
                        className="ml-auto h-8 w-32 text-right tabular-nums"
                        inputMode="numeric"
                        autoComplete="off"
                        value={draft[rate]}
                        disabled={save.isPending}
                        aria-label={`${t("chosen")} ${t(rate)}`}
                        aria-invalid={bad.includes(rate)}
                        onChange={(e) => setTyped({ ...draft, [rate]: e.target.value })}
                      />,
                    ]),
                  ) as Record<Rate, React.ReactNode>
                }
                action={
                  <Button type="submit" size="sm" disabled={!limits || same || !found.names_known || save.isPending}>
                    {save.isPending && <Loader2 className="size-3.5 animate-spin" />}
                    {t("save")}
                  </Button>
                }
              />
              <TotalLine found={found} limits={seen} />
            </TableBody>
          </Table>
        </div>
        <Note>{t(found.input_known ? "withoutCached" : "inputUnknown")}</Note>
        {bad.length > 0 && (
          <p role="alert" className="text-sm text-destructive">
            {t("badNumber")}
          </p>
        )}
      </form>
      {until && found.hours.length > 0 && (
        <>
          <div className="space-y-1">
            <WhatIfText path={whatIfPath(found, days, target, seen)} days={days} />
            {found.left_out > 0 && <p className="text-sm break-keep">{t("leftOut", { minutes: found.left_out.toLocaleString() })}</p>}
            {found.without_replicas > 0 && <p className="text-sm break-keep">{t("withoutReplicas", { minutes: found.without_replicas.toLocaleString() })}</p>}
          </div>
          <BusyChart found={found} until={Date.parse(until)} limits={seen} />
        </>
      )}
    </>
  );
}

export function ModelCapacity({ modelName }: { modelName: string }) {
  const t = useTranslations("modelCapacity");
  const moment = useMoment();
  const [days, setDays] = useState(14);
  const [asked, setAsked] = useState<number | null>(null);
  const [typed, setTyped] = useState<{ draft: Draft; basis: Basis } | null>(null);
  const { data: found, error, dataUpdatedAt, isPlaceholderData } = useModelCapacity(modelName, days, asked);
  const target = asked ?? found?.first_token ?? 5;
  const until = found?.until ? Date.parse(found.until) : null;

  return (
    <div className="space-y-5">
      <div className="space-y-1">
        <h2 className="font-semibold">{t("title")}</h2>
        <p className="text-sm break-keep text-muted-foreground">{t("blocksNothing")}</p>
        {found && found.names.length > 1 && <p className="text-sm break-keep wrap-anywhere">{t("sharedNames", { names: found.names.join(", ") })}</p>}
        {found && found.partly_shared.length > 0 && <p className="text-sm break-keep wrap-anywhere">{t("partlyShared", { names: found.partly_shared.join(", ") })}</p>}
        {found && !found.names_known && (
          <p role="status" className="text-sm break-keep text-destructive">
            {t("namesUnknown")}
          </p>
        )}
      </div>
      <div className="space-y-1.5">
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-sm">
          <div className="flex items-center gap-2">
            <span>{t("target")}</span>
            <FormSelect size="sm" aria-label={t("target")} value={target} onValueChange={(value) => setAsked(Number(value))}>
              {TARGETS.map((count) => (
                <FormSelectItem key={count} value={count}>
                  {t("seconds", { count })}
                </FormSelectItem>
              ))}
            </FormSelect>
          </div>
          <div className="flex items-center gap-2">
            <span>{t("period")}</span>
            <FormSelect size="sm" aria-label={t("period")} value={days} onValueChange={(value) => setDays(Number(value))}>
              {PERIODS.map((count) => (
                <FormSelectItem key={count} value={count}>
                  {t("lastDays", { count })}
                </FormSelectItem>
              ))}
            </FormSelect>
          </div>
          {until && <span className="text-muted-foreground">{t("until", { time: moment(until) })}</span>}
        </div>
        {found && <Note>{t(found.basis ? "periodHintReplicas" : "periodHint")}</Note>}
        {found?.since && found.hours.length > 0 && <p className="text-sm break-keep">{t("since", { time: moment(parseServerDate(found.since).getTime()) })}</p>}
        {until && dataUpdatedAt - until > 3 * HOUR && <p className="text-sm break-keep">{t("late")}</p>}
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error.message}</p>}
      {found ? (
        <div className={cn("space-y-5", isPlaceholderData && "opacity-60")}>
          <Values
            // What was typed for one replica means something else for the whole model.
            key={JSON.stringify(basisMessage(found.basis))}
            found={found}
            target={target}
            days={days}
            typed={typed && sameBasis(typed.basis, found.basis) ? typed.draft : null}
            setTyped={(draft) => setTyped(draft && { draft, basis: found.basis })}
            model={modelName}
          />
        </div>
      ) : (
        !error && <p aria-busy="true" className="text-sm text-muted-foreground">{t("loading")}</p>
      )}
    </div>
  );
}
