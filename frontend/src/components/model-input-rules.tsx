"use client";

// Which model answers a call to this one, by how long the input is and whether an image or a file is in it.
// The gateway follows the rule. What a rule may cost somebody is shown before it is saved.

import { useEffect, useId, useRef, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { Loader2, Plus, TriangleAlert, X } from "lucide-react";
import { toast } from "sonner";

import { Note } from "@/components/subject-limits";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useCheckInputRule, useInputRules, useSaveInputRule } from "@/hooks/use-input-rules";
import {
  addRow, draftOf, isSaved, modelPath, MOST_ROWS, problemsOf, removeRow, setRow, stepsOf,
  type Caution, type Draft, type InputRules, type List, type Problem, type Row, type Steps,
} from "@/lib/input-rules";
import { parseServerDate, useLocaleTag } from "@/lib/locale";

/** For users too: "입력 24,000 토큰까지는 glm, 그보다 길면 glm-long 모델이 답합니다." */
export function WhoAnswers({ rule }: { rule: Steps }) {
  const t = useTranslations("inputRules");
  const say = (steps: Steps["text"]) =>
    steps.map(({ up_to, model }) => (up_to ? t("sayUpTo", { tokens: up_to.toLocaleString(), model }) : steps.length > 1 ? t("sayLonger", { model }) : model)).join(", ");
  return (
    <div className="space-y-0.5 text-sm break-keep wrap-anywhere">
      <p>{t(rule.media ? "sayText" : "sayAll", { who: say(rule.text) })}</p>
      {rule.media && <p>{t("sayMedia", { who: say(rule.media) })}</p>}
      <Note>
        {t("sayCounts")} {!rule.count_on_server && t("sayEstimated")}
      </Note>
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

type RowsProps = { list: List; rows: Row[]; change: (rows: Row[]) => void; problems: Record<string, Problem>; id: string; disabled: boolean };

function Rows({ list, rows, change, problems, id, disabled }: RowsProps) {
  const t = useTranslations("inputRules");
  // On a phone the button that removes a row stands beside the length, and the model below both.
  const cells = "grid grid-cols-[minmax(0,1fr)_2.25rem] gap-x-3 gap-y-1.5 @xl:grid-cols-[13rem_minmax(0,1fr)_2.25rem]";

  const field = (at: number, cell: keyof Row, label: string) => {
    const name = `${list}.${at}.${cell}`;
    const problem = problems[name];
    return {
      id: `${id}-${name}`,
      "aria-label": t("cell", { list: t(list), number: at + 1, label }),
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
    return problems[name] && <p id={`${id}-${name}-problem`} className="text-xs break-keep text-destructive">{t(`problem.${problems[name]}`)}</p>;
  };

  return (
    <div className="space-y-2">
      <div aria-hidden="true" className={`${cells} hidden text-xs text-muted-foreground @xl:grid`}>
        <span>{t("length")}</span>
        <span>{t("calls")}</span>
      </div>
      <ul className="space-y-3 @xl:space-y-2">
        {rows.map((row, at) => {
          const last = at === rows.length - 1;
          return (
            <li key={at} className={cells}>
              <div className="space-y-1">
                {last ? (
                  <p className="text-sm @xl:py-2">{t(rows.length > 1 ? "longer" : "everything")}</p>
                ) : (
                  <div className="flex items-center gap-2 text-sm">
                    <Input {...field(at, "upTo", t("length"))} inputMode="numeric" className="w-32 text-right tabular-nums" />
                    <span className="shrink-0">{t("upTo")}</span>
                  </div>
                )}
                {!last && problem(at, "upTo")}
              </div>
              <div className="order-last col-span-2 space-y-1 @xl:order-none @xl:col-span-1">
                <Input {...field(at, "model", t("calls"))} list={`${id}-models`} maxLength={256} placeholder={t("chooseModel")} />
                {problem(at, "model")}
              </div>
              {!last && (
                <Button type="button" variant="ghost" size="icon" aria-label={t("removeRow", { list: t(list), number: at + 1 })} disabled={disabled} onClick={() => change(removeRow(rows, at))}>
                  <X className="size-4" />
                </Button>
              )}
            </li>
          );
        })}
      </ul>
      {rows.length < MOST_ROWS && (
        <Button type="button" variant="outline" size="sm" disabled={disabled} onClick={() => change(addRow(rows))}>
          <Plus className="size-3.5" />
          {t("addRow")}
        </Button>
      )}
    </div>
  );
}

/** How the gateway finds out which row a request belongs to. */
function LengthFrom({ onServer, change, id, disabled }: { onServer: boolean; change: (onServer: boolean) => void; id: string; disabled: boolean }) {
  const t = useTranslations("inputRules");
  return (
    <fieldset className="space-y-2">
      <legend className="mb-2 text-sm font-medium">{t("lengthFrom")}</legend>
      {([false, true] as const).map((server) => {
        const name = server ? "counted" : "estimated";
        return (
          <div key={name} className="flex items-start gap-2 text-sm">
            <input
              type="radio"
              id={`${id}-${name}`}
              name={`${id}-length`}
              className="mt-1 shrink-0"
              checked={onServer === server}
              disabled={disabled}
              aria-describedby={`${id}-${name}-hint`}
              onChange={() => change(server)}
            />
            <div className="space-y-0.5">
              <label htmlFor={`${id}-${name}`}>{t(name)}</label>
              <p id={`${id}-${name}-hint`} className="text-xs break-keep text-muted-foreground">{t(`${name}Hint`)}</p>
            </div>
          </div>
        );
      })}
    </fieldset>
  );
}

function RuleForm({ model, found, typed, setTyped }: { model: string; found: InputRules; typed: Draft | null; setTyped: (draft: Draft | null) => void }) {
  const t = useTranslations("inputRules");
  const tag = useLocaleTag();
  const id = useId();
  const check = useCheckInputRule(model);
  const save = useSaveInputRule(model);
  const [tried, setTried] = useState(false);
  // What the backend said to mind, and about which draft.
  const [told, setTold] = useState<{ draft: Draft; cautions: Caution[] } | null>(null);

  const { rule } = found;
  const known = !!found.models?.includes(model);
  const draft = typed ?? draftOf(model, rule);
  // The rule that this draft began with. Somebody else may save another one meanwhile.
  const [seen, setSeen] = useState(rule?.updated_at ?? null);
  const change = (draft: Draft) => {
    if (!typed) setSeen(rule?.updated_at ?? null);
    setTyped(draft);
  };
  const problems = tried ? problemsOf(draft, found.models) : {};
  const cautions = told && told.draft === typed ? told.cautions : null;
  const busy = check.isPending || save.isPending;
  // They push the button that saves out of sight.
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (cautions) end.current?.scrollIntoView({ block: "nearest" });
  }, [cautions]);

  const failed = (error: Error) => toast.error(error.message);
  const close = () => {
    setTyped(null);
    setTried(false);
    setTold(null);
  };
  const store = (steps: Steps | null) =>
    save.mutate(steps && { ...steps, seen }, {
      onSuccess: () => {
        close();
        toast.success(t(steps ? "saved" : "removed"));
      },
      onError: failed,
    });

  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (busy) return;
    setTried(true);
    const [first] = Object.keys(problemsOf(draft, found.models));
    if (first) return document.getElementById(`${id}-${first}`)?.focus();
    const steps = stepsOf(draft);
    if (cautions) return store(steps);
    check.mutate(steps, {
      onSuccess: ({ cautions }) => {
        if (!cautions.length) return store(steps);
        change(draft);
        setTold({ draft, cautions });
      },
      onError: failed,
    });
  }

  const lists = { id, problems, disabled: busy };
  return (
    <form onSubmit={submit} noValidate className="@container max-w-3xl space-y-5">
      <datalist id={`${id}-models`}>
        {found.models?.map((name) => (
          <option key={name} value={name} />
        ))}
      </datalist>
      <Rows {...lists} list="text" rows={draft.text} change={(text) => change({ ...draft, text })} />
      <div className="space-y-3">
        <div className="space-y-1">
          <label className="flex items-center gap-2 text-sm font-medium">
            <input type="checkbox" checked={!!draft.media} disabled={busy} onChange={(e) => change({ ...draft, media: e.target.checked ? [{ upTo: "", model: "" }] : null })} />
            {t("mediaApart")}
          </label>
          {!draft.media && <Note>{t("mediaSame")}</Note>}
        </div>
        {draft.media && <Rows {...lists} list="media" rows={draft.media} change={(media) => change({ ...draft, media })} />}
      </div>
      <LengthFrom id={id} disabled={busy} onServer={draft.countOnServer} change={(countOnServer) => change({ ...draft, countOnServer })} />
      <div className="space-y-0.5">
        <Note>{t("lengthHint")}</Note>
        <Note>{t("tooLongHint")}</Note>
        <Note>{t("countsHint")}</Note>
      </div>
      {problems.rule && <p role="alert" className="text-sm text-destructive">{t("problem.oneModel")}</p>}
      <div ref={end} className="space-y-5">
        {cautions ? <Cautions title={t("mindBefore")} cautions={cautions} called={model} /> : !typed && <Cautions title={t("mind")} cautions={found.cautions} called={model} />}
        <div className="flex flex-wrap items-center gap-2">
          <Button type="submit" disabled={busy || !known || isSaved(draft, rule)}>
            {busy && <Loader2 className="size-3.5 animate-spin" />}
            {t(cautions ? "saveAnyway" : "save")}
          </Button>
          {typed && (
            <Button type="button" variant="outline" disabled={busy} onClick={close}>
              {t("cancel")}
            </Button>
          )}
          {rule && (
            <Button type="button" variant="ghost" className="text-destructive" disabled={busy} onClick={() => window.confirm(t("removeConfirm", { model })) && store(null)}>
              {t("remove")}
            </Button>
          )}
        </div>
      </div>
      {rule && (
        <Note>
          {t("savedBy", {
            time: parseServerDate(rule.updated_at).toLocaleString(tag, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }),
            user: rule.updated_by ?? "-",
          })}
        </Note>
      )}
    </form>
  );
}

export function ModelInputRules({ modelName }: { modelName: string }) {
  const t = useTranslations("inputRules");
  const { data: found, error } = useInputRules(modelName);
  const [typed, setTyped] = useState<Draft | null>(null);
  const editing = !!found?.rule || !!typed;
  const known = !!found?.models?.includes(modelName);

  return (
    <div className="space-y-5">
      <div className="space-y-1">
        <h2 className="font-semibold">{t("title")}</h2>
        {found && <p className="text-sm break-keep wrap-anywhere text-muted-foreground">{t(editing ? "intro" : known || !found.models ? "none" : "problem.unknownModel", { model: modelName })}</p>}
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
      {found && editing && <RuleForm model={modelName} found={found} typed={typed} setTyped={setTyped} />}
      {found && !editing && (
        <Button type="button" disabled={!known} onClick={() => setTyped(draftOf(modelName, null))}>
          {t("create")}
        </Button>
      )}
    </div>
  );
}
