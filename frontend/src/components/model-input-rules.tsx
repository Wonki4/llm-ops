"use client";

// Which model answers a call to this one, by how long the input is and whether an image or a file is in it.
// The gateway follows the rule. What a rule may cost somebody is shown before it is saved.

import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { Loader2, Plus, TriangleAlert, X } from "lucide-react";
import { toast } from "sonner";

import { useAsk } from "@/components/confirm-dialog";
import { Note } from "@/components/subject-limits";
import { Button } from "@/components/ui/button";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import { useCheckInputRule, useInputRules, useSaveInputRule } from "@/hooks/use-input-rules";
import {
  addRow, draftOf, isSaved, modelPath, MOST_ROWS, problemsOf, removeRow, setRow, stepsOf,
  type Caution, type Draft, type InputRules, type List, type Problem, type Row, type Step, type Steps,
} from "@/lib/input-rules";
import { parseServerDate } from "@/lib/format";
import { useLocaleTag } from "@/lib/locale";

const STACK = "rounded-lg border bg-background";
/** The stacks stand beside each other where there is room for two. */
const PAIR = "grid items-start gap-x-6 gap-y-5 @2xl:grid-cols-2";

type MostInput = InputRules["max_input"];

/** The line between two models, with the number of tokens on it. */
export function Between({ children }: { children: ReactNode }) {
  return (
    <div className="relative flex px-3 before:absolute before:inset-x-0 before:top-1/2 before:border-t before:border-border">
      <div className="relative bg-background">{children}</div>
    </div>
  );
}

/** The models that answer: the higher one the shorter input, the lower one the longer. Smaller where it is one thing among others. */
function Stack({ title, steps, most }: { title: string; steps: Step[]; most?: MostInput }) {
  const t = useTranslations("inputRules");
  return (
    <section className="min-w-0 space-y-2">
      <h3 className={most ? "text-sm font-medium" : "text-xs text-muted-foreground"}>{title}</h3>
      <ol className={STACK}>
        {steps.map(({ up_to, model }, at) => (
          <li key={at}>
            <div className={`flex items-center justify-between gap-3 px-4 ${most ? "py-3" : "py-1.5"}`}>
              <span className="min-w-0 text-sm font-medium wrap-anywhere">{model}</span>
              {most?.[model] && <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{t("most", { tokens: most[model].toLocaleString() })}</span>}
            </div>
            {up_to && (
              <Between>
                <p className="rounded-full border px-3 py-0.5 text-xs tabular-nums">{t("tokens", { tokens: up_to.toLocaleString() })}</p>
              </Between>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}

function Stacks({ rule, most, children }: { rule: Steps; most?: MostInput; children: ReactNode }) {
  const t = useTranslations("inputRules");
  return (
    <div className="@container max-w-4xl space-y-2">
      <div className={PAIR}>
        <Stack title={t(rule.media ? "text" : "all")} steps={rule.text} most={most} />
        {rule.media && <Stack title={t("media")} steps={rule.media} most={most} />}
      </div>
      <div className="space-y-0.5">
        {[rule.text, rule.media].some((steps) => steps && steps.length > 1) && <Note>{t("order")}</Note>}
        <Note>{children}</Note>
      </div>
    </div>
  );
}

/** For users too. */
export function WhoAnswers({ rule }: { rule: Steps }) {
  const t = useTranslations("inputRules");
  return (
    <div className="space-y-2 pt-2 break-keep">
      <h2 className="text-sm font-medium">{t("who")}</h2>
      <Stacks rule={rule}>
        {t("sayCounts")} {!rule.count_on_server && t("sayEstimated")}
      </Stacks>
    </div>
  );
}

function CautionText({ caution, called }: { caution: Caution; called: string }) {
  const t = useTranslations("inputRules");
  const { kind, model } = caution;
  switch (kind) {
    case "teams":
    case "people":
      return (
        <>
          {t(`caution.${kind}`, { called, model, count: caution.count })}{" "}
          <Link className="underline" href={modelPath(model, "assignments")} aria-label={t("openAssignmentsOf", { model })}>
            {t("openAssignments")}
          </Link>
        </>
      );
    case "groups":
      return t("caution.groups", { model, groups: caution.groups.join(", "), count: caution.groups.length });
    case "over_limit":
      return t("caution.over_limit", { model, upTo: caution.up_to.toLocaleString(), most: caution.max_input.toLocaleString() });
    case "too_small":
      return t("caution.too_small", { model, above: caution.above.toLocaleString(), most: caution.max_input.toLocaleString() });
    case "mode":
      return t("caution.mode", { called, model, mode: caution.mode, calledMode: caution.called_mode });
    default:
      return t(`caution.${kind}`, { called, model });
  }
}

function Cautions({ title, cautions, called }: { title: string; cautions: Caution[]; called: string }) {
  if (!cautions.length) return null;
  return (
    <div role="status" className="space-y-2 rounded-lg border border-amber-500/50 bg-amber-500/10 p-3 text-sm">
      <p className="flex items-center gap-2 font-medium">
        <TriangleAlert aria-hidden="true" className="size-4 shrink-0" />
        {title}
      </p>
      <ul className="list-disc space-y-1 ps-5 break-keep wrap-anywhere">
        {cautions.map((caution) => (
          <li key={JSON.stringify(caution)}>
            <CautionText caution={caution} called={called} />
          </li>
        ))}
      </ul>
    </div>
  );
}

type StackFormProps = {
  title: string; list: List; rows: Row[]; change: (rows: Row[]) => void; most: MostInput; problems: Record<string, Problem>; id: string; disabled: boolean;
};

/** The same stack with its cells open. */
function StackForm({ title, list, rows, change, most, problems, id, disabled }: StackFormProps) {
  const t = useTranslations("inputRules");
  const field = (at: number, cell: keyof Row, label: string) => {
    const name = `${list}.${at}.${cell}`;
    const problem = problems[name];
    return {
      id: `${id}-${name}`,
      "aria-label": label,
      "aria-invalid": !!problem,
      "aria-describedby": problem ? `${id}-${name}-problem` : undefined,
      autoComplete: "off",
      disabled,
      value: rows[at][cell],
      onChange: (e: React.ChangeEvent<HTMLInputElement>) => change(setRow(rows, at, { [cell]: e.target.value })),
    };
  };
  const problem = (at: number, cell: keyof Row) => {
    const name = `${list}.${at}.${cell}`;
    return problems[name] && <p id={`${id}-${name}-problem`} className="px-3 pt-1 text-xs break-keep text-destructive">{t(`problem.${problems[name]}`)}</p>;
  };

  return (
    <div className="space-y-2">
      <ol className={STACK}>
        {rows.map((row, at) => {
          const takes = most?.[row.model.trim()];
          return (
            <li key={at}>
              <div className="py-3">
                <div className="flex items-center gap-2 px-3">
                  <Input {...field(at, "model", t("modelAt", { list: title, number: at + 1 }))} list={`${id}-models`} maxLength={256} placeholder={t("chooseModel")} />
                  {takes && <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{t("most", { tokens: takes.toLocaleString() })}</span>}
                  {rows.length > 1 && (
                    <Button type="button" variant="ghost" size="icon" className="-me-1" aria-label={t("removeModel", { list: title, number: at + 1 })} disabled={disabled} onClick={() => change(removeRow(rows, at))}>
                      <X className="size-4" />
                    </Button>
                  )}
                </div>
                {problem(at, "model")}
              </div>
              {at < rows.length - 1 && (
                <>
                  <Between>
                    <div className="flex items-center gap-2 pe-2 text-sm">
                      <Input {...field(at, "upTo", t("limitAt", { list: title, number: at + 1 }))} inputMode="numeric" className="w-28 text-right tabular-nums" />
                      {t("unit")}
                    </div>
                  </Between>
                  {problem(at, "upTo")}
                </>
              )}
            </li>
          );
        })}
      </ol>
      {rows.length < MOST_ROWS && (
        <Button type="button" variant="outline" size="sm" disabled={disabled} onClick={() => change(addRow(rows))}>
          <Plus className="size-3.5" />
          {t("addModel")}
        </Button>
      )}
    </div>
  );
}

/** What is typed, and when the rule that it began with was saved. Somebody else may save another one meanwhile. */
type Open = { draft: Draft; seen: string | null };

function RuleForm({ model, found, open, setOpen }: { model: string; found: InputRules; open: Open; setOpen: (open: Open | null) => void }) {
  const t = useTranslations("inputRules");
  const id = useId();
  const check = useCheckInputRule(model);
  const save = useSaveInputRule(model);
  const ask = useAsk();
  const [tried, setTried] = useState(false);
  // What the backend said to mind, and about which draft.
  const [told, setTold] = useState<{ draft: Draft; cautions: Caution[] } | null>(null);

  const { rule } = found;
  const { draft, seen } = open;
  const known = !!found.models?.includes(model);
  const change = (cells: Partial<Draft>) => setOpen({ draft: { ...draft, ...cells }, seen });
  const problems = tried ? problemsOf(draft, found.models) : {};
  const cautions = told && told.draft === draft ? told.cautions : null;
  const busy = check.isPending || save.isPending;
  // They push the button that saves out of sight.
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (cautions) end.current?.scrollIntoView({ block: "nearest" });
  }, [cautions]);

  const failed = (error: Error) => toast.error(error.message);
  async function store(steps: Steps | null) {
    await save.mutateAsync(steps && { ...steps, seen });
    setOpen(null);
    toast.success(t(steps ? "saved" : "removed"));
  }

  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    setTried(true);
    const [first] = Object.keys(problemsOf(draft, found.models));
    if (first) return document.getElementById(`${id}-${first}`)?.focus();
    const steps = stepsOf(draft);
    if (cautions) return store(steps).catch(failed);
    check.mutate(steps, {
      onSuccess: ({ cautions }) => (cautions.length ? setTold({ draft, cautions }) : store(steps).catch(failed)),
      onError: failed,
    });
  }

  const stacks = { id, problems, disabled: busy, most: found.max_input };
  const textTitle = t(draft.media ? "text" : "all");
  return (
    <form onSubmit={submit} noValidate className="@container max-w-4xl space-y-5">
      <datalist id={`${id}-models`}>
        {found.models?.map((name) => (
          <option key={name} value={name} />
        ))}
      </datalist>
      <div className={PAIR}>
        <div className="min-w-0 space-y-2">
          <h3 className="text-sm font-medium">{textTitle}</h3>
          <StackForm {...stacks} title={textTitle} list="text" rows={draft.text} change={(text) => change({ text })} />
          <Note>{t("order")}</Note>
        </div>
        <div className="min-w-0 space-y-2">
          <label className="flex items-center gap-2 text-sm font-medium">
            <input type="checkbox" checked={!!draft.media} disabled={busy} onChange={(e) => change({ media: e.target.checked ? [{ upTo: "", model: "" }] : null })} />
            {t("mediaApart")}
          </label>
          {draft.media && <StackForm {...stacks} title={t("media")} list="media" rows={draft.media} change={(media) => change({ media })} />}
          {draft.media && <Note>{t("mediaCount")}</Note>}
        </div>
      </div>
      <div className="space-y-1.5">
        <label id={`${id}-from`} htmlFor={`${id}-length`} className="block text-sm font-medium">
          {t("lengthFrom")}
        </label>
        <FormSelect id={`${id}-length`} className="w-64" aria-describedby={`${id}-length-hint`} disabled={busy} value={draft.countOnServer ? "counted" : "estimated"} onValueChange={(way) => change({ countOnServer: way === "counted" })}>
          <FormSelectItem value="estimated">{t("estimated")}</FormSelectItem>
          <FormSelectItem value="counted">{t("counted")}</FormSelectItem>
        </FormSelect>
        <p id={`${id}-length-hint`} className="text-xs break-keep text-muted-foreground">{t(draft.countOnServer ? "countedHint" : "estimatedHint")}</p>
      </div>
      <div className="space-y-0.5">
        <Note>{t("tooLongHint")}</Note>
        <Note>{t("countsHint")}</Note>
      </div>
      {problems.rule && <p role="alert" className="text-sm text-destructive">{t("problem.oneModel")}</p>}
      <div ref={end} className="space-y-5">
        {cautions && <Cautions title={t("mindBefore")} cautions={cautions} called={model} />}
        <div className="flex flex-wrap items-center gap-2">
          <Button type="submit" disabled={busy || !known || isSaved(draft, rule)}>
            {busy && <Loader2 className="size-3.5 animate-spin" />}
            {t(cautions ? "saveAnyway" : "save")}
          </Button>
          <Button type="button" variant="outline" disabled={busy} onClick={() => setOpen(null)}>
            {t("cancel")}
          </Button>
          {rule && (
            <Button type="button" variant="ghost" className="text-destructive" disabled={busy} onClick={() => ask("removeInputRule", { model }, () => store(null))}>
              {t("remove")}
            </Button>
          )}
        </div>
      </div>
    </form>
  );
}

function SavedRule({ model, rule, found }: { model: string; rule: NonNullable<InputRules["rule"]>; found: InputRules }) {
  const t = useTranslations("inputRules");
  const tag = useLocaleTag();
  const time = parseServerDate(rule.updated_at).toLocaleString(tag, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  return (
    <div className="max-w-4xl space-y-5">
      <Stacks rule={rule} most={found.max_input ?? {}}>
        {t(rule.count_on_server ? "byServer" : "byEstimate")} {t("savedBy", { time, user: rule.updated_by ?? "-" })}
      </Stacks>
      <Cautions title={t("mind")} cautions={found.cautions} called={model} />
    </div>
  );
}

export function ModelInputRules({ modelName }: { modelName: string }) {
  const t = useTranslations("inputRules");
  const { data: found, error } = useInputRules(modelName);
  const [open, setOpen] = useState<Open | null>(null);
  const rule = found?.rule;
  const known = !!found?.models?.includes(modelName);
  // The button that opens or closes the form goes away with it, and the focus with the button.
  const title = useRef<HTMLHeadingElement>(null);
  const turn = (open: Open | null) => {
    setOpen(open);
    title.current?.focus();
  };
  const edit = () => turn({ draft: draftOf(modelName, rule ?? null), seen: rule?.updated_at ?? null });

  return (
    <div className="space-y-5">
      <div className="space-y-1">
        <div className="flex max-w-4xl items-center justify-between gap-3">
          <h2 ref={title} tabIndex={-1} className="font-semibold outline-none">{t("title")}</h2>
          {rule && !open && (
            <Button type="button" variant="outline" size="sm" onClick={edit}>
              {t("edit")}
            </Button>
          )}
        </div>
        {found && !rule && !open && <p className="text-sm break-keep wrap-anywhere text-muted-foreground">{t(known || !found.models ? "none" : "problem.unknownModel", { model: modelName })}</p>}
        {found && found.called_by.length > 0 && (
          <p className="text-sm break-keep wrap-anywhere">
            {t("calledBy")}{" "}
            {found.called_by.map((name, i) => (
              <span key={name}>
                {i > 0 && ", "}
                <Link className="underline" href={modelPath(name, "inputs")}>
                  {name}
                </Link>
              </span>
            ))}
          </p>
        )}
        {found && !found.models && (
          <p role="status" className="text-sm break-keep text-destructive">
            {t("modelsUnknown")}
          </p>
        )}
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error.message}</p>}
      {!found && !error && <p aria-busy="true" className="text-sm text-muted-foreground">{t("loading")}</p>}
      {found && open && <RuleForm model={modelName} found={found} open={open} setOpen={(next) => (next ? setOpen(next) : turn(null))} />}
      {found && rule && !open && <SavedRule model={modelName} rule={rule} found={found} />}
      {found && !rule && !open && (
        <Button type="button" disabled={!known} onClick={edit}>
          {t("create")}
        </Button>
      )}
    </div>
  );
}
