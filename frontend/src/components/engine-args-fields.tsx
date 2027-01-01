"use client";

import { useTranslations } from "next-intl";

import type { EngineArgs, ServingEngine } from "@/types";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ENGINE_ARG_FIELDS, argLabelKey, type EngineArgField } from "@/lib/serving-engines";
import { cn } from "@/lib/utils";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";

/** The label column of a form row: fixed width beside the control, stacked above it on phones. */
export const ROW_GRID = "grid grid-cols-1 gap-x-4 gap-y-1 sm:grid-cols-[8.5rem_minmax(0,1fr)] sm:items-start";
const ROW_LABEL = "text-xs font-normal leading-4 text-muted-foreground sm:pt-2";

/** What is wrong with a field, by the id of its control. */
export type FieldErrors = Record<string, string | undefined>;

/** Marks a control as wrong and ties it to the text under it. */
export function invalidProps(id: string, error: string | undefined) {
  return error ? { "aria-invalid": true, "aria-describedby": `${id}-error` } as const : {};
}

export function FieldError({ id, error }: { id: string; error: string | undefined }) {
  return error ? <p id={`${id}-error`} className="text-xs text-destructive">{error}</p> : null;
}

/** Labelled form row: label on the left, control (+ hint) on the right; `span2` spans both columns of a 2-col grid. */
export function Field({
  id, label, required, span2, hint, error, children,
}: { id: string; label: string; required?: boolean; span2?: boolean; hint?: string; error?: string; children: React.ReactNode }) {
  return (
    <div className={cn(ROW_GRID, span2 && "sm:col-span-2")}>
      <Label htmlFor={id} className={ROW_LABEL}>
        <span>
          {label}
          {required && <span className="text-destructive"> *</span>}
        </span>
      </Label>
      <div className="min-w-0 space-y-1">
        {children}
        <FieldError id={id} error={error} />
        {hint && <p className="text-xs leading-snug text-muted-foreground">{hint}</p>}
      </div>
    </div>
  );
}

/** Monospace multi-line input for line-oriented lists (args, env, labels). */
export function Area({
  id, value, onChange, placeholder, rows = 3, nowrap, error, "aria-label": name,
}: {
  id: string; value: string; onChange: (v: string) => void; placeholder?: string; rows?: number;
  /** Keep lines unwrapped (scroll sideways) — for indentation-sensitive text like YAML. */
  nowrap?: boolean;
  error?: string;
  /** Where no `Field` with this id names it. */
  "aria-label"?: string;
}) {
  return (
    <textarea
      id={id}
      aria-label={name}
      {...invalidProps(id, error)}
      rows={rows}
      wrap={nowrap ? "off" : undefined}
      spellCheck={nowrap ? false : undefined}
      value={value}
      placeholder={placeholder}
      onChange={(e) => onChange(e.target.value)}
      className="w-full rounded-md border border-input bg-transparent px-3 py-1.5 font-mono text-xs leading-relaxed placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40"
    />
  );
}

export type EngineArgValue = string | number | boolean | undefined;

/** Merge one structured engine arg, retaining an explicit false for flags that default on. */
export function withEngineArg(values: EngineArgs | null | undefined, key: string, value: EngineArgValue): EngineArgs | null {
  const next: EngineArgs = { ...(values ?? {}) };
  if (value === undefined || value === "") delete next[key];
  else next[key] = value;
  return Object.keys(next).length ? next : null;
}

/** The engine's structured flags as typed inputs + checkboxes. */
export function EngineArgsFields({
  engine, values, extraArgs, onChange, errors, idPrefix = "recipe-arg",
}: {
  engine: ServingEngine;
  values: EngineArgs | null;
  extraArgs?: string[] | null;
  onChange: (key: string, value: EngineArgValue) => void;
  errors?: FieldErrors;
  idPrefix?: string;
}) {
  const t = useTranslations("servingRecipes");
  const fields = ENGINE_ARG_FIELDS[engine];
  const scalar = fields.filter((f) => f.type !== "bool");
  const bools = fields.filter((f) => f.type === "bool");
  const get = (key: string) => values?.[key];
  const num = (key: string): number | "" => {
    const v = get(key);
    return typeof v === "number" ? v : "";
  };

  const inputFor = (f: EngineArgField) => {
    const id = `${idPrefix}-${f.key}`;
    switch (f.type) {
      case "int":
        return (
          <Input
            id={id} type="number" step={1} min={f.min} placeholder={f.placeholder}
            value={num(f.key)}
            onChange={(e) => onChange(f.key, e.target.value === "" ? undefined : Number(e.target.value))}
          />
        );
      case "float":
        return (
          <Input
            id={id} type="number" step={f.step} min={f.min} max={f.max} placeholder={f.placeholder}
            value={num(f.key)}
            onChange={(e) => onChange(f.key, e.target.value === "" ? undefined : Number(e.target.value))}
          />
        );
      case "text":
        return (
          <Input id={id} {...invalidProps(id, errors?.[id])} placeholder={f.placeholder} value={String(get(f.key) ?? "")} onChange={(e) => onChange(f.key, e.target.value)} />
        );
      case "select":
        return (
          <FormSelect
            id={id}
            value={String(get(f.key) ?? "")}
            onValueChange={(selectedValue) => onChange(f.key, selectedValue)}
            className="w-full"
          >
            {f.options.map((o) => <FormSelectItem key={o} value={o}>{o === "" ? "-" : o}</FormSelectItem>)}
          </FormSelect>
        );
      default:
        return null;
    }
  };

  return (
    <>
      <div className="grid grid-cols-1 gap-x-3 gap-y-2 sm:grid-cols-2">
        {scalar.map((f) => (
          // A long name takes two lines. The fields of one row stay on one height all the same.
          <div key={f.key} className="row-span-2 grid min-w-0 grid-rows-subgrid gap-y-0.5">
            <Label htmlFor={`${idPrefix}-${f.key}`} className="block self-end text-xs font-normal break-keep text-muted-foreground">
              <span className="me-1.5">{t(argLabelKey(f.key))}</span>
              <span className="inline-block font-mono">--{f.key}</span>
            </Label>
            <div className="space-y-0.5">
              {inputFor(f)}
              <FieldError id={`${idPrefix}-${f.key}`} error={errors?.[`${idPrefix}-${f.key}`]} />
            </div>
          </div>
        ))}
      </div>
      {bools.length > 0 && (
        <div className={ROW_GRID}>
          <div className={ROW_LABEL}>{t("engineFlags")}</div>
          <div className="flex flex-wrap gap-x-5 gap-y-1.5 sm:pt-1.5">
            {bools.map((f) => {
              const flag = `--${f.key}`;
              const manual = f.defaultOn && extraArgs?.includes(flag);
              return (
                <label key={f.key} className="flex items-start gap-1.5 text-xs" title={manual ? t("setInExtraArgs") : flag}>
                  <input type="checkbox" disabled={manual} checked={manual || (get(f.key) ?? f.defaultOn) === true}
                    onChange={(e) => onChange(f.key, e.target.checked ? true : (f.defaultOn ? false : undefined))} />
                  {/* The option moves to the next line as a whole, it does not break in the middle. */}
                  <span className="min-w-0 break-keep">
                    {t(argLabelKey(f.key))}{" "}
                    <span className="inline-block font-mono text-muted-foreground">{flag}</span>
                    {manual && <span className="text-muted-foreground"> ({t("setInExtraArgs")})</span>}
                  </span>
                </label>
              );
            })}
          </div>
        </div>
      )}
    </>
  );
}
