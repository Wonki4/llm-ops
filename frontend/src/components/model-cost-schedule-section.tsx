"use client";

import { useId, useState } from "react";
import { Loader2, Pencil, Plus, Trash2, X, Save } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { apiFetch } from "@/lib/api";
import { pricePerMillion, TOKENS_PER_MILLION } from "@/lib/model-pricing";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useAsk } from "@/components/confirm-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card, CardContent } from "@/components/ui/card";
import { ToneBadge } from "@/components/state-badge";
import { Badge } from "@/components/ui/badge";

// ─── Types ──────────────────────────────────────────────────────

interface RuleBody {
  days_of_week: number[];
  hour_start_local: number;
  hour_end_local: number;
  input_cost_per_token: number;
  output_cost_per_token: number;
  cache_read_cost_per_token: number | null;
  priority: number;
  enabled: boolean;
}

interface CostRule extends RuleBody {
  id: string;
  timezone: string;
}

function useCostSchedule(modelName: string) {
  return useQuery({
    queryKey: ["cost-schedule", modelName],
    queryFn: () =>
      apiFetch<{ rules: CostRule[] }>(`/api/models/${encodeURIComponent(modelName)}/cost-schedule`),
  });
}

function useRefreshCostRules(modelName: string) {
  const client = useQueryClient();
  return () => {
    client.invalidateQueries({ queryKey: ["cost-schedule", modelName] });
    client.invalidateQueries({ queryKey: ["model-summary", modelName] });
  };
}

// ─── Form state ─────────────────────────────────────────────────

interface FormState {
  daysKst: number[];
  hourStartKst: string; // string for input control
  hourEndKst: string;
  inputCost: string;
  outputCost: string;
  cacheReadCost: string; // per-1M; "" = unset (null)
  priority: string;
  enabled: boolean;
}

function toPerMillion(perToken: number): string {
  return (perToken * TOKENS_PER_MILLION).toString();
}

function ruleToForm(rule: CostRule | null): FormState {
  if (!rule) {
    return {
      daysKst: [],
      hourStartKst: "",
      hourEndKst: "",
      inputCost: "",
      outputCost: "",
      cacheReadCost: "",
      priority: "0",
      enabled: true,
    };
  }
  return {
    daysKst: [...rule.days_of_week].sort((a, b) => a - b),
    hourStartKst: String(rule.hour_start_local),
    hourEndKst: String(rule.hour_end_local),
    inputCost: toPerMillion(rule.input_cost_per_token),
    outputCost: toPerMillion(rule.output_cost_per_token),
    cacheReadCost: rule.cache_read_cost_per_token != null ? toPerMillion(rule.cache_read_cost_per_token) : "",
    priority: String(rule.priority),
    enabled: rule.enabled,
  };
}

function formToBody(form: FormState, t: ReturnType<typeof useTranslations>): RuleBody | string {
  if (form.daysKst.length === 0) return t("validation.selectDays");
  const hs = Number(form.hourStartKst);
  const he = Number(form.hourEndKst);
  if (!Number.isInteger(hs) || hs < 0 || hs > 23) return t("validation.invalidStartHour");
  if (!Number.isInteger(he) || he < 1 || he > 24) return t("validation.invalidEndHour");
  if (hs === he) return t("validation.sameStartEnd");
  const inCostPerMillion = Number(form.inputCost);
  const outCostPerMillion = Number(form.outputCost);
  if (!form.inputCost.trim() || !Number.isFinite(inCostPerMillion) || inCostPerMillion < 0)
    return t("validation.invalidInputCost");
  if (!form.outputCost.trim() || !Number.isFinite(outCostPerMillion) || outCostPerMillion < 0)
    return t("validation.invalidOutputCost");
  // Cache-read is optional: "" = leave unset (null = don't touch LiteLLM's value).
  const cacheReadTrimmed = form.cacheReadCost.trim();
  let cacheReadPerToken: number | null = null;
  if (cacheReadTrimmed !== "") {
    const cacheReadPerMillion = Number(cacheReadTrimmed);
    if (!Number.isFinite(cacheReadPerMillion) || cacheReadPerMillion < 0)
      return t("validation.invalidCacheReadCost");
    cacheReadPerToken = cacheReadPerMillion / TOKENS_PER_MILLION;
  }

  return {
    days_of_week: [...form.daysKst].sort((a, b) => a - b),
    hour_start_local: hs,
    hour_end_local: he,
    input_cost_per_token: inCostPerMillion / TOKENS_PER_MILLION,
    output_cost_per_token: outCostPerMillion / TOKENS_PER_MILLION,
    cache_read_cost_per_token: cacheReadPerToken,
    priority: Number(form.priority) || 0,
    enabled: form.enabled,
  };
}

// ─── UI ─────────────────────────────────────────────────────────

function DaySelector({ value, onChange }: { value: number[]; onChange: (days: number[]) => void }) {
  const t = useTranslations("modelCostSchedule");
  const dayLabels = [t("mon"), t("tue"), t("wed"), t("thu"), t("fri"), t("sat"), t("sun")];
  return (
    <div className="flex gap-1">
      {dayLabels.map((label, idx) => {
        const day = idx + 1; // ISO weekday
        const active = value.includes(day);
        return (
          <button
            key={day}
            type="button"
            onClick={() => {
              const next = active ? value.filter((d) => d !== day) : [...value, day].sort();
              onChange(next);
            }}
            className={`flex h-7 w-7 items-center justify-center rounded text-xs ${
              active
                ? "bg-primary text-primary-foreground"
                : "border border-input bg-transparent hover:bg-muted"
            }`}
          >
            {label}
          </button>
        );
      })}
    </div>
  );
}

function RuleForm({
  modelName,
  rule,
  onDone,
}: {
  modelName: string;
  rule: CostRule | null;
  onDone: () => void;
}) {
  const t = useTranslations("modelCostSchedule");
  const tc = useTranslations("common");
  const id = useId();
  const [form, setForm] = useState<FormState>(ruleToForm(rule));
  const refreshRules = useRefreshCostRules(modelName);
  const save = useMutation({
    mutationFn: (body: RuleBody) => apiFetch<CostRule>(
      rule ? `/api/models/cost-schedule/${rule.id}` : `/api/models/${encodeURIComponent(modelName)}/cost-schedule`,
      { method: rule ? "PUT" : "POST", body: JSON.stringify(body) },
    ),
    onSuccess: () => {
      refreshRules();
      toast.success(t(rule ? "toast.ruleSaved" : "toast.ruleAdded"));
      onDone();
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : t(rule ? "toast.saveFailed" : "toast.addFailed")),
  });

  function handleSave() {
    const result = formToBody(form, t);
    if (typeof result === "string") {
      toast.error(result);
      return;
    }
    save.mutate(result);
  }

  return (
    <div className="space-y-3 rounded-md border bg-muted/30 p-3">
      <div>
        <label className="text-xs text-muted-foreground">{t("form.daysKst")}</label>
        <DaySelector
          value={form.daysKst}
          onChange={(days) => setForm((f) => ({ ...f, daysKst: days }))}
        />
        <p className="text-xs text-muted-foreground mt-1">
          {t("form.daySpanningHint")}
        </p>
      </div>
      <div className="grid grid-cols-2 gap-2">
        <div>
          <label htmlFor={`${id}-from`} className="text-xs text-muted-foreground">{t("form.startHour")}</label>
          <Input
            id={`${id}-from`}
            type="number"
            min="0"
            max="23"
            value={form.hourStartKst}
            onChange={(e) => setForm((f) => ({ ...f, hourStartKst: e.target.value }))}
            className="h-8 text-sm"
          />
        </div>
        <div>
          <label htmlFor={`${id}-until`} className="text-xs text-muted-foreground">{t("form.endHour")}</label>
          <Input
            id={`${id}-until`}
            type="number"
            min="1"
            max="24"
            value={form.hourEndKst}
            onChange={(e) => setForm((f) => ({ ...f, hourEndKst: e.target.value }))}
            className="h-8 text-sm"
          />
        </div>
      </div>
      <div className="grid grid-cols-2 gap-2">
        <div>
          <label htmlFor={`${id}-input`} className="text-xs text-muted-foreground">{t("form.inputCost")}</label>
          <Input
            id={`${id}-input`}
            type="number"
            step="0.01"
            min="0"
            value={form.inputCost}
            onChange={(e) => setForm((f) => ({ ...f, inputCost: e.target.value }))}
            className="h-8 text-sm font-mono"
          />
        </div>
        <div>
          <label htmlFor={`${id}-output`} className="text-xs text-muted-foreground">{t("form.outputCost")}</label>
          <Input
            id={`${id}-output`}
            type="number"
            step="0.01"
            min="0"
            value={form.outputCost}
            onChange={(e) => setForm((f) => ({ ...f, outputCost: e.target.value }))}
            className="h-8 text-sm font-mono"
          />
        </div>
      </div>
      <div>
        <label htmlFor={`${id}-cached`} className="text-xs text-muted-foreground">{t("form.cacheReadCost")}</label>
        <Input
          id={`${id}-cached`}
          type="number"
          step="0.01"
          min="0"
          value={form.cacheReadCost}
          onChange={(e) => setForm((f) => ({ ...f, cacheReadCost: e.target.value }))}
          className="h-8 text-sm font-mono"
          placeholder={t("form.cacheReadCostPlaceholder")}
        />
        <p className="mt-0.5 text-xs text-muted-foreground">{t("form.cacheReadCostHint")}</p>
      </div>
      <div className="grid grid-cols-2 gap-2 items-end">
        <div>
          <label htmlFor={`${id}-priority`} className="text-xs text-muted-foreground">{t("form.priority")}</label>
          <Input
            id={`${id}-priority`}
            type="number"
            value={form.priority}
            onChange={(e) => setForm((f) => ({ ...f, priority: e.target.value }))}
            className="h-8 text-sm"
          />
        </div>
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={form.enabled}
            onChange={(e) => setForm((f) => ({ ...f, enabled: e.target.checked }))}
          />
          {t("form.enabled")}
        </label>
      </div>
      <div className="flex gap-1">
        <Button size="sm" onClick={handleSave} disabled={save.isPending}>
          {save.isPending ? <Loader2 className="size-3 animate-spin" /> : <Save className="size-3" />}
          {tc("save")}
        </Button>
        <Button size="sm" variant="ghost" onClick={onDone}>
          <X className="size-3" />
          {tc("cancel")}
        </Button>
      </div>
    </div>
  );
}

function RuleRow({ modelName, rule }: { modelName: string; rule: CostRule }) {
  const t = useTranslations("modelCostSchedule");
  const tc = useTranslations("common");
  const [editing, setEditing] = useState(false);
  const refreshRules = useRefreshCostRules(modelName);
  const ask = useAsk();
  const deleteMutation = useMutation({
    mutationFn: () => apiFetch(`/api/models/cost-schedule/${rule.id}`, { method: "DELETE" }),
    onSuccess: () => {
      refreshRules();
      toast.success(t("toast.ruleDeleted"));
    },
  });

  if (editing) {
    return <RuleForm modelName={modelName} rule={rule} onDone={() => setEditing(false)} />;
  }

  const dayNames = [t("mon"), t("tue"), t("wed"), t("thu"), t("fri"), t("sat"), t("sun")];
  const dayLabels = rule.days_of_week.map((d) => dayNames[d - 1]).join(", ");
  const [from, until] = [rule.hour_start_local, rule.hour_end_local].map((hour) => `${String(hour).padStart(2, "0")}:00`);
  const hours = `${from}–${until} ${rule.timezone}`;

  return (
    <Card>
      <CardContent className="pt-3 pb-3 space-y-1.5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 flex-wrap">
            <Badge variant="outline">
              {dayLabels}
            </Badge>
            <span className="text-xs font-mono">
              {hours}
            </span>
            <ToneBadge tone={rule.enabled ? "good" : "quiet"}>
              {rule.enabled ? t("rule.active") : t("rule.inactive")}
            </ToneBadge>
            <span className="text-xs text-muted-foreground">{t("rule.priority", { priority: rule.priority })}</span>
          </div>
          <div className="flex gap-1">
            <Button variant="ghost" size="icon-xs" onClick={() => setEditing(true)} aria-label={tc("edit")}>
              <Pencil className="size-3" />
            </Button>
            <Button
              variant="ghost"
              size="icon-xs"
              onClick={() => ask("deletePriceRule", { when: `${dayLabels} ${hours}` }, () => deleteMutation.mutateAsync())}
              disabled={deleteMutation.isPending}
              aria-label={tc("delete")}
            >
              <Trash2 className="size-3 text-destructive" />
            </Button>
          </div>
        </div>
        <div className="text-xs font-mono text-muted-foreground">
          {t(rule.cache_read_cost_per_token == null ? "rule.prices" : "rule.pricesCached", {
            input: pricePerMillion(rule.input_cost_per_token),
            output: pricePerMillion(rule.output_cost_per_token),
            cached: pricePerMillion(rule.cache_read_cost_per_token ?? 0),
          })}
        </div>
      </CardContent>
    </Card>
  );
}

export function ModelCostScheduleSection({ modelName }: { modelName: string }) {
  const t = useTranslations("modelCostSchedule");
  const { data, isLoading } = useCostSchedule(modelName);
  const [adding, setAdding] = useState(false);

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <p className="text-xs text-muted-foreground">
          {t("description")}
        </p>
        {!adding && (
          <Button size="sm" variant="outline" onClick={() => setAdding(true)}>
            <Plus className="size-3" />
            {t("addRule")}
          </Button>
        )}
      </div>
      {adding && <RuleForm modelName={modelName} rule={null} onDone={() => setAdding(false)} />}
      {isLoading ? (
        <div className="flex items-center justify-center py-3">
          <Loader2 className="size-4 animate-spin text-muted-foreground" />
        </div>
      ) : data && data.rules.length > 0 ? (
        <div className="space-y-2">
          {data.rules.map((r) => (
            <RuleRow key={r.id} modelName={modelName} rule={r} />
          ))}
        </div>
      ) : !adding ? (
        <div className="text-xs text-muted-foreground py-2">{t("noRules")}</div>
      ) : null}
    </div>
  );
}
