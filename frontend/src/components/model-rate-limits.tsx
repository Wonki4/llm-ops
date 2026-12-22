"use client";

import { Fragment, useMemo, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { Loader2, Pencil, Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useAdminUsers, useDiscoverTeams, useMe, useModels, useMyTeams } from "@/hooks/use-api";
import { useDebounced } from "@/hooks/use-debounced";
import {
  useAppliedRateLimits,
  useDeleteRateLimit,
  useModelRateLimits,
  useMyRateLimits,
  useSaveRateLimit,
  type LitellmModelLimit,
  type RateLimitInput,
} from "@/hooks/use-model-rate-limits";
import { buildAccessGroupIndex, mayCall } from "@/lib/access-groups";
import {
  byModel,
  changeableSubject,
  limitsInTeam,
  limitsOfKey,
  limitsOfUser,
  ownsRule,
  parseLimit,
  RATE_LIMIT_SCOPES,
  replaced,
  type AppliedRateLimit,
  type Rate,
  type RateLimitPage,
  type RateLimitRule,
  type RateLimitScope,
  type RateLimitSubject,
} from "@/lib/model-rate-limits";
import type { ApiKey, Team, TeamMembership } from "@/types";

const EVERYONE = { team_id: "", user_id: "", key_hash: "" };

const asText = (value: number | null) => (value === null ? "" : String(value));

type Texts = ReturnType<typeof useTranslations<"modelRateLimits">>;

function shown(value: number | null, t: Texts) {
  return value === null ? <span className="text-muted-foreground">{t("unlimited")}</span> : value.toLocaleString();
}

/** The person, team or key a limit is about. */
function target(
  limit: { scope: RateLimitScope; user_id: string; team_id: string; team_alias: string | null; key_hash: string; key_alias: string | null },
  t: Texts,
) {
  const team = limit.team_alias || limit.team_id;
  if (limit.scope === "key") return limit.key_hash ? limit.key_alias || `${limit.key_hash.slice(0, 12)}…` : t("eachKey");
  if (limit.scope === "team") return team || t("eachTeam");
  if (limit.scope === "team_user") return `${team} · ${limit.user_id || t("eachMember")}`;
  return limit.user_id || t("eachUser");
}

function Intro({ t }: { t: Texts }) {
  return (
    <p className="text-sm text-muted-foreground">
      {t("hint")} {t("needsRedis")}
    </p>
  );
}

function LimitInputs({
  id,
  rpm,
  tpm,
  onRpm,
  onTpm,
  t,
}: {
  id: string;
  rpm: string;
  tpm: string;
  onRpm: (v: string) => void;
  onTpm: (v: string) => void;
  t: Texts;
}) {
  return (
    <>
      {(
        [
          ["RPM", rpm, onRpm],
          ["TPM", tpm, onTpm],
        ] as const
      ).map(([name, value, change]) => (
        <div key={name} className="w-36 space-y-1">
          <Label htmlFor={`${id}-${name}`}>{name}</Label>
          <Input
            id={`${id}-${name}`}
            inputMode="numeric"
            value={value}
            placeholder={t("unlimited")}
            aria-invalid={parseLimit(value) === undefined || undefined}
            onChange={(e) => change(e.target.value)}
          />
        </div>
      ))}
    </>
  );
}

// ─── One exception ────────────────────────────────────────────

interface Draft {
  model: string;
  scope: RateLimitScope;
  team_id: string;
  user_id: string;
  key_hash: string;
  rpm: string;
  tpm: string;
}

interface Choices {
  /** Fields the page already decides. */
  fixed: Partial<Draft>;
  scopes: RateLimitScope[];
  /** Limits to start a new exception from. */
  limits: (RateLimitSubject & { model: string; scope: RateLimitScope; rpm: number | null; tpm: number | null })[];
  teams?: { id: string; name: string }[];
  keys?: { id: string; name: string }[];
}

interface UserPickerProps {
  id: string;
  value: string;
  onPick: (id: string) => void;
  search: string;
  onSearch: (text: string) => void;
  t: Texts;
}

function UserPicker({ id, value, onPick, search, onSearch, t }: UserPickerProps) {
  const settled = useDebounced(search.trim(), 300);
  const users = useAdminUsers(1, 8, settled, "");
  if (value)
    return (
      <div className="flex items-center gap-2 text-sm">
        <span className="font-medium">{value}</span>
        <Button type="button" variant="ghost" size="sm" onClick={() => onPick("")}>
          {t("pickAnother")}
        </Button>
      </div>
    );
  return (
    <div className="space-y-1">
      <Input id={id} value={search} placeholder={t("searchUser")} onChange={(e) => onSearch(e.target.value)} />
      {settled && (
        <ul className="max-h-44 overflow-y-auto rounded-md border text-sm">
          {users.data?.users.map((u) => (
            <li key={u.user_id}>
              <button type="button" className="w-full px-3 py-1.5 text-left hover:bg-muted" onClick={() => onPick(u.user_id)}>
                {u.user_id} <span className="text-muted-foreground">{u.display_name || u.email}</span>
              </button>
            </li>
          ))}
          {users.data?.users.length === 0 && <li className="px-3 py-1.5 text-muted-foreground">{t("noUsers")}</li>}
        </ul>
      )}
    </div>
  );
}

function ExceptionDialog({ start, editing, choices, onClose }: { start: Draft; editing: string | null; choices: Choices; onClose: () => void }) {
  const t = useTranslations("modelRateLimits");
  const tc = useTranslations("common");
  // A new exception starts from the limit it replaces, until a number is typed.
  const [typed, setTyped] = useState(editing !== null);
  const filled = (d: Draft): Draft => {
    const from = replaced(choices.limits, d);
    return { ...d, rpm: asText(from?.rpm ?? null), tpm: asText(from?.tpm ?? null) };
  };
  const [draft, setDraft] = useState(() => (typed ? start : filled(start)));
  const [search, setSearch] = useState("");
  const [error, setError] = useState<string | null>(null);
  const save = useSaveRateLimit();
  const allTeams = useDiscoverTeams();
  const models = useModels();
  const change = (part: Partial<Draft>) => setDraft((d) => (typed ? { ...d, ...part } : filled({ ...d, ...part })));
  const type = (part: Partial<Draft>) => {
    setTyped(true);
    setDraft((d) => ({ ...d, ...part }));
  };

  const { fixed } = choices;
  const teams = choices.teams ?? allTeams.data?.map((x) => ({ id: x.team_id, name: x.team_alias || x.team_id })) ?? [];
  const wantsTeam = draft.scope === "team" || draft.scope === "team_user";
  const wantsUser = draft.scope === "user" || draft.scope === "team_user";
  // A member limit without a person is the limit for every member of the team.
  const memberOptional = draft.scope === "team_user" && fixed.user_id === undefined;

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const rpm = parseLimit(draft.rpm);
    const tpm = parseLimit(draft.tpm);
    if (rpm === undefined || tpm === undefined) return setError(t("badNumber"));
    if (!draft.model.trim()) return setError(t("needsModel"));
    if (wantsTeam && !draft.team_id) return setError(t("needsTeam"));
    if (wantsUser && !draft.user_id && !memberOptional) return setError(t("needsUser"));
    // Saved like this, a limit meant for one person would be everyone's in the team.
    if (wantsUser && !draft.user_id && search.trim()) return setError(t("needsPick"));
    if (draft.scope === "key" && !draft.key_hash) return setError(t("needsKey"));
    const body: RateLimitInput = {
      model: draft.model.trim(),
      scope: draft.scope,
      team_id: wantsTeam ? draft.team_id : "",
      user_id: wantsUser ? draft.user_id : "",
      key_hash: draft.scope === "key" ? draft.key_hash : "",
      rpm,
      tpm,
    };
    save.mutate(body, {
      onSuccess: () => {
        toast.success(t("saved"));
        onClose();
      },
      onError: (e) => setError(e.message),
    });
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <form onSubmit={submit} className="space-y-4">
          <DialogHeader>
            <DialogTitle>{editing ? t("changeLimit") : t("addException")}</DialogTitle>
            <DialogDescription>{editing ?? t("exceptionsHint")}</DialogDescription>
          </DialogHeader>
          {!editing && (
            <>
              {fixed.model === undefined && (
                <div className="space-y-1">
                  <Label htmlFor="limit-model">{t("model")}</Label>
                  <Input id="limit-model" list="limit-models" value={draft.model} onChange={(e) => change({ model: e.target.value })} />
                  <datalist id="limit-models">
                    {models.data?.map((m) => <option key={m.model_name} value={m.model_name} />)}
                  </datalist>
                </div>
              )}
              <div className="space-y-1">
                <Label htmlFor="limit-scope">{t("scope")}</Label>
                <FormSelect id="limit-scope" value={draft.scope} onValueChange={(v) => change({ scope: v as RateLimitScope })}>
                  {choices.scopes.map((s) => (
                    <FormSelectItem key={s} value={s}>
                      {t(`scope_${s}`)}
                    </FormSelectItem>
                  ))}
                </FormSelect>
                <p className="text-xs text-muted-foreground">{t(`scopeHint_${draft.scope}`)}</p>
              </div>
              {wantsTeam && fixed.team_id === undefined && (
                <div className="space-y-1">
                  <Label htmlFor="limit-team">{t("scope_team")}</Label>
                  <FormSelect id="limit-team" value={draft.team_id} onValueChange={(v) => change({ team_id: v })}>
                    {teams.map((x) => (
                      <FormSelectItem key={x.id} value={x.id}>
                        {x.name}
                      </FormSelectItem>
                    ))}
                  </FormSelect>
                </div>
              )}
              {wantsUser && fixed.user_id === undefined && (
                <div className="space-y-1">
                  <Label htmlFor="limit-user">{t("person")}</Label>
                  <UserPicker id="limit-user" value={draft.user_id} onPick={(user_id) => change({ user_id })} search={search} onSearch={setSearch} t={t} />
                  {memberOptional && <p className="text-xs text-muted-foreground">{t("memberOptional")}</p>}
                </div>
              )}
              {draft.scope === "key" && (
                <div className="space-y-1">
                  <Label htmlFor="limit-key">{t("scope_key")}</Label>
                  <FormSelect id="limit-key" value={draft.key_hash} onValueChange={(v) => change({ key_hash: v })}>
                    {choices.keys?.map((x) => (
                      <FormSelectItem key={x.id} value={x.id}>
                        {x.name}
                      </FormSelectItem>
                    ))}
                  </FormSelect>
                </div>
              )}
            </>
          )}
          <div className="flex gap-4">
            <LimitInputs id="limit" rpm={draft.rpm} tpm={draft.tpm} onRpm={(rpm) => type({ rpm })} onTpm={(tpm) => type({ tpm })} t={t} />
          </div>
          <p className="text-xs text-muted-foreground">{t("replacesDefault")}</p>
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              {tc("cancel")}
            </Button>
            <Button type="submit" disabled={save.isPending}>
              {save.isPending && <Loader2 className="size-4 animate-spin" />}
              {tc("save")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function RowActions({ name, onEdit, ruleId }: { name: string; onEdit?: () => void; ruleId?: string }) {
  const t = useTranslations("modelRateLimits");
  const remove = useDeleteRateLimit();
  function confirmRemove() {
    if (!ruleId || !window.confirm(t("removeConfirm", { name }))) return;
    remove.mutate(ruleId, { onSuccess: () => toast.success(t("removed")), onError: (e) => toast.error(e.message) });
  }
  return (
    <div className="flex justify-end gap-1">
      {onEdit && (
        <Button variant="ghost" size="icon" aria-label={t("changeOf", { name })} onClick={onEdit}>
          <Pencil className="size-3.5" />
        </Button>
      )}
      {ruleId && (
        <Button variant="ghost" size="icon" aria-label={t("removeOf", { name })} disabled={remove.isPending} onClick={confirmRemove}>
          <Trash2 className="size-3.5" />
        </Button>
      )}
    </div>
  );
}

// ─── A model's page ───────────────────────────────────────────

function DefaultRow({ model, scope, rule }: { model: string; scope: RateLimitScope; rule?: RateLimitRule }) {
  const t = useTranslations("modelRateLimits");
  const tc = useTranslations("common");
  const [rpm, setRpm] = useState(asText(rule?.rpm ?? null));
  const [tpm, setTpm] = useState(asText(rule?.tpm ?? null));
  const save = useSaveRateLimit();
  const next = { rpm: parseLimit(rpm), tpm: parseLimit(tpm) };
  const valid = next.rpm !== undefined && next.tpm !== undefined;
  const changed = next.rpm !== (rule?.rpm ?? null) || next.tpm !== (rule?.tpm ?? null);
  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (next.rpm === undefined || next.tpm === undefined) return;
    save.mutate(
      { ...EVERYONE, model, scope, rpm: next.rpm, tpm: next.tpm },
      { onSuccess: () => toast.success(t("saved")), onError: (e) => toast.error(e.message) },
    );
  }
  return (
    <form onSubmit={submit} className="flex flex-wrap items-end gap-4 border-b py-4 last:border-0">
      <div className="min-w-56 flex-1">
        <p className="font-medium">{t(`scope_${scope}`)}</p>
        <p className="text-xs text-muted-foreground">{t(`scopeHint_${scope}`)}</p>
      </div>
      <LimitInputs id={`default-${scope}`} rpm={rpm} tpm={tpm} onRpm={setRpm} onTpm={setTpm} t={t} />
      <Button type="submit" variant="outline" disabled={!valid || !changed || save.isPending}>
        {tc("save")}
      </Button>
      {!valid && (
        <p role="alert" className="w-full text-right text-xs text-destructive">
          {t("badNumber")}
        </p>
      )}
    </form>
  );
}

function LitellmLimits({ limits, t }: { limits: LitellmModelLimit[]; t: Texts }) {
  return (
    <section className="space-y-2">
      <h2 className="font-semibold">{t("litellmLimits")}</h2>
      <p className="text-sm text-muted-foreground">{t("litellmLimitsHint")}</p>
      <div className="rounded-lg border">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{t("scope")}</TableHead>
              <TableHead>{t("target")}</TableHead>
              <TableHead className="text-right">RPM</TableHead>
              <TableHead className="text-right">TPM</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {limits.map((x) => (
              <TableRow key={`${x.scope}-${x.subject}`}>
                <TableCell>{t(`scope_${x.scope}`)}</TableCell>
                <TableCell>
                  {x.name || `${x.subject.slice(0, 12)}…`} {x.owner && <span className="text-muted-foreground">{x.owner}</span>}
                </TableCell>
                <TableCell className="text-right tabular-nums">{x.rpm?.toLocaleString() ?? "-"}</TableCell>
                <TableCell className="text-right tabular-nums">{x.tpm?.toLocaleString() ?? "-"}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </section>
  );
}

/** The limits of one model: the defaults for everyone and the exceptions. */
export function ModelRateLimitTab({ modelName }: { modelName: string }) {
  const t = useTranslations("modelRateLimits");
  const query = useModelRateLimits(modelName);
  const [dialog, setDialog] = useState<{ start: Draft; editing: string | null } | null>(null);
  if (query.isPending) return <p aria-busy="true">{t("loading")}</p>;
  if (query.isError) return <p role="alert">{query.error.message}</p>;

  const isDefault = (r: RateLimitRule) => !r.team_id && !r.user_id && !r.key_hash;
  const exceptions = byModel(query.data.rules.filter((r) => !isDefault(r)))[0]?.[1] ?? [];
  const empty: Draft = { ...EVERYONE, model: modelName, scope: "user", rpm: "", tpm: "" };
  return (
    <div className="max-w-4xl space-y-8">
      <Intro t={t} />
      <section className="space-y-2">
        <h2 className="font-semibold">{t("defaults")}</h2>
        <p className="text-sm text-muted-foreground">{t("defaultsHint")}</p>
        <div className="rounded-lg border px-4">
          {RATE_LIMIT_SCOPES.map((scope) => {
            const rule = query.data.rules.find((r) => r.scope === scope && isDefault(r));
            return <DefaultRow key={`${scope}-${rule?.updated_at}`} model={modelName} scope={scope} rule={rule} />;
          })}
        </div>
      </section>
      <section className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="font-semibold">{t("exceptions")}</h2>
            <p className="text-sm text-muted-foreground">
              {t("exceptionsHint")} {t("keyExceptionsHint")}
            </p>
          </div>
          <Button size="sm" onClick={() => setDialog({ start: empty, editing: null })}>
            <Plus className="size-4" />
            {t("addException")}
          </Button>
        </div>
        {exceptions.length === 0 ? (
          <p className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">{t("noExceptions")}</p>
        ) : (
          <div className="rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("scope")}</TableHead>
                  <TableHead>{t("target")}</TableHead>
                  <TableHead className="text-right">RPM</TableHead>
                  <TableHead className="text-right">TPM</TableHead>
                  <TableHead>{t("changedBy")}</TableHead>
                  <TableHead className="w-20" />
                </TableRow>
              </TableHeader>
              <TableBody>
                {exceptions.map((r) => {
                  const name = target(r, t);
                  return (
                    <TableRow key={r.id}>
                      <TableCell>{t(`scope_${r.scope}`)}</TableCell>
                      <TableCell>
                        {name} {r.key_owner && <span className="text-muted-foreground">{r.key_owner}</span>}
                      </TableCell>
                      <TableCell className="text-right tabular-nums">{shown(r.rpm, t)}</TableCell>
                      <TableCell className="text-right tabular-nums">{shown(r.tpm, t)}</TableCell>
                      <TableCell className="text-sm text-muted-foreground">{r.updated_by}</TableCell>
                      <TableCell>
                        <RowActions
                          name={name}
                          ruleId={r.id}
                          onEdit={() => setDialog({ start: { ...r, rpm: asText(r.rpm), tpm: asText(r.tpm) }, editing: `${t(`scope_${r.scope}`)} · ${name}` })}
                        />
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        )}
      </section>
      {query.data.litellm.length > 0 && <LitellmLimits limits={query.data.litellm} t={t} />}
      {dialog && (
        <ExceptionDialog {...dialog} choices={{ fixed: { model: modelName }, scopes: ["user", "team_user", "team"], limits: query.data.rules }} onClose={() => setDialog(null)} />
      )}
    </div>
  );
}

// ─── A user's or a team's page ────────────────────────────────

function AppliedTable({ limits, actions }: { limits: AppliedRateLimit[]; actions: (limit: AppliedRateLimit) => React.ReactNode }) {
  const t = useTranslations("modelRateLimits");
  return (
    <div className="rounded-lg border">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>{t("scope")}</TableHead>
            <TableHead>{t("target")}</TableHead>
            <TableHead className="text-right">RPM</TableHead>
            <TableHead className="text-right">TPM</TableHead>
            <TableHead>{t("source")}</TableHead>
            <TableHead className="w-20" />
          </TableRow>
        </TableHeader>
        <TableBody>
          {byModel(limits).map(([model, list]) => (
            <Fragment key={model}>
              <TableRow className="bg-muted/40 hover:bg-muted/40">
                <TableCell colSpan={6} className="font-mono text-xs font-medium">
                  {model}
                </TableCell>
              </TableRow>
              {list.map((x) => (
                <TableRow key={`${x.rule_id}-${x.team_id}-${x.user_id}-${x.key_hash}`}>
                  <TableCell title={t(`scopeHint_${x.scope}`)}>{t(`scope_${x.scope}`)}</TableCell>
                  <TableCell>{target(x, t)}</TableCell>
                  <TableCell className="text-right tabular-nums">{shown(x.rpm, t)}</TableCell>
                  <TableCell className="text-right tabular-nums">{shown(x.tpm, t)}</TableCell>
                  <TableCell>
                    <Badge variant={x.source === "exception" ? "secondary" : "outline"}>{t(`source_${x.source}`)}</Badge>
                  </TableCell>
                  <TableCell>{actions(x)}</TableCell>
                </TableRow>
              ))}
            </Fragment>
          ))}
        </TableBody>
      </Table>
    </div>
  );
}

/** What applies to a user or a team, with exceptions for them. Super users only. */
export function AppliedRateLimits({
  page,
  teams,
  keys,
}: {
  page: RateLimitPage;
  teams?: { id: string; name: string }[];
  keys?: { id: string; name: string }[];
}) {
  const t = useTranslations("modelRateLimits");
  const query = useAppliedRateLimits(page);
  const [dialog, setDialog] = useState<{ start: Draft; editing: string | null } | null>(null);
  const ofTeam = page.teamId !== undefined;
  const fixed: Partial<Draft> = ofTeam ? { team_id: page.teamId } : { user_id: page.userId };
  const scopes: RateLimitScope[] = ofTeam ? ["team", "team_user"] : ["user", "team_user", "key"];
  const empty: Draft = { ...EVERYONE, model: "", rpm: "", tpm: "", ...fixed, scope: scopes[0] };

  return (
    <Card>
      <CardHeader className="flex flex-col items-start justify-between gap-3 sm:flex-row">
        <div className="space-y-1">
          <CardTitle className="text-base">{t("title")}</CardTitle>
          <Intro t={t} />
        </div>
        <Button size="sm" className="shrink-0" onClick={() => setDialog({ start: empty, editing: null })}>
          <Plus className="size-4" />
          {t("addException")}
        </Button>
      </CardHeader>
      <CardContent>
        {query.isPending && <p aria-busy="true">{t("loading")}</p>}
        {query.isError && <p role="alert">{query.error.message}</p>}
        {query.data?.length === 0 && <p className="text-sm text-muted-foreground">{t("noLimits")}</p>}
        {!!query.data?.length && (
          <AppliedTable
            limits={query.data}
            actions={(x) => {
              const subject = changeableSubject(x, page);
              const name = target(x, t);
              if (!subject)
                return x.scope === "team" ? (
                  <Link className="text-xs underline" href={`/admin/teams/${encodeURIComponent(x.team_id)}?tab=budget`}>
                    {t("onTeamPage")}
                  </Link>
                ) : null;
              return (
                <RowActions
                  name={`${x.model} ${name}`}
                  ruleId={ownsRule(x, page) ? x.rule_id : undefined}
                  onEdit={() =>
                    setDialog({
                      start: { ...subject, model: x.model, scope: x.scope, rpm: asText(x.rpm), tpm: asText(x.tpm) },
                      editing: `${x.model} · ${t(`scope_${x.scope}`)} · ${name}`,
                    })
                  }
                />
              );
            }}
          />
        )}
      </CardContent>
      {dialog && <ExceptionDialog {...dialog} choices={{ fixed, scopes, teams, keys, limits: query.data ?? [] }} onClose={() => setDialog(null)} />}
    </Card>
  );
}

// ─── The signed-in user's own limits ─────────────────────────
// Each screen shows what is set for its own subject: a key, the user, or a team and the user in it.

const totalOf = (x?: { rpm_limit?: number | null; tpm_limit?: number | null }): Rate => ({ rpm: x?.rpm_limit ?? null, tpm: x?.tpm_limit ?? null });

function Limit({ value, t }: { value: number | null; t: Texts }) {
  return value?.toLocaleString() ?? <span className="font-normal text-muted-foreground">{t("noLimit")}</span>;
}

interface KeyLimits {
  /** The key's own limit over all models together. */
  total: Rate | null;
  models: ReturnType<typeof limitsOfKey>;
}

/** The limits of each of the signed-in user's keys, or null without any. Leaves out models it cannot call. */
export function useKeyLimits(): (key: ApiKey) => KeyLimits | null {
  const limits = useMyRateLimits().data;
  const models = useModels().data;
  const teams = useMyTeams().data;
  const me = useMe().data;
  const index = useMemo(() => buildAccessGroupIndex(models), [models]);
  const byName = useMemo(() => new Map(models?.map((m) => [m.model_name, m])), [models]);
  return (key) => {
    const owner = key.team_id ? teams?.find((x) => x.team_id === key.team_id) : me?.models && { models: me.models };
    const ofModels = limitsOfKey(limits ?? [], key).filter((x) => mayCall(x.model, key.models, owner, index, byName));
    const total = key.rpm_limit != null || key.tpm_limit != null ? totalOf(key) : null;
    return total || ofModels.length > 0 ? { total, models: ofModels } : null;
  };
}

const FEW = 5;

/** The row under a key: the key's limits, over all models together and per model. */
export function KeyLimitsRow({ limits, colSpan }: { limits: KeyLimits | null; colSpan: number }) {
  const t = useTranslations("modelRateLimits");
  const [all, setAll] = useState(false);
  if (!limits) return null;
  const { total, models } = limits;
  const rates = (rate: Rate) =>
    (["tpm", "rpm"] as const).map((kind) => (
      <span key={kind} className="flex justify-between gap-2 tabular-nums">
        <span className="font-normal text-muted-foreground">{kind.toUpperCase()}</span>
        <Limit value={rate[kind]} t={t} />
      </span>
    ));
  return (
    <TableRow data-testid="key-model-limits" className="hover:bg-transparent">
      <TableCell colSpan={colSpan} className="pt-0 pb-3">
        <div className="inline-grid grid-cols-[auto_auto_auto] gap-x-6 gap-y-1 rounded-md bg-muted/50 px-3 py-2 text-xs">
          {total && (
            <div className="col-span-3 grid grid-cols-subgrid font-bold not-last:mb-1 not-last:border-b not-last:pb-1.5">
              <span>{t("allModels")}</span>
              {rates(total)}
            </div>
          )}
          {(all ? models : models.slice(0, FEW)).map((x) => (
            <Fragment key={x.model}>
              <span className="font-mono">{x.model}</span>
              {rates(x)}
            </Fragment>
          ))}
          {models.length > FEW && (
            <button type="button" className="col-span-3 text-left text-primary hover:underline" onClick={() => setAll(!all)}>
              {all ? t("fewerModels") : t("moreModels", { count: models.length - FEW })}
            </button>
          )}
        </div>
      </TableCell>
    </TableRow>
  );
}

/** Limits over all models together, if any are given, then per model. */
function LimitsCard<T>({
  title,
  hint,
  columns,
  total,
  models,
  cells,
}: {
  title: string;
  hint: string;
  columns: string[];
  total?: T;
  models: (T & { model: string })[];
  cells: (row: T) => React.ReactNode;
}) {
  const t = useTranslations("modelRateLimits");
  if (!total && models.length === 0) return null;
  return (
    <Card data-testid="rate-limits">
      <CardHeader>
        <CardTitle className="text-base">{title}</CardTitle>
        <p className="text-sm text-muted-foreground">{hint}</p>
      </CardHeader>
      <CardContent>
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                {[t("model"), ...columns].map((name) => (
                  <TableHead key={name}>{name}</TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody className="tabular-nums [&_td]:align-top">
              {total && (
                <TableRow className="font-bold">
                  <TableCell>{t("allModels")}</TableCell>
                  {cells(total)}
                </TableRow>
              )}
              {models.map((x) => (
                <TableRow key={x.model}>
                  <TableCell className="font-mono text-xs leading-5">{x.model}</TableCell>
                  {cells(x)}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      </CardContent>
    </Card>
  );
}

function RateCell({ rate, t }: { rate: Rate; t: Texts }) {
  return (
    <TableCell>
      {rate.tpm === null && rate.rpm === null && <Limit value={null} t={t} />}
      {rate.tpm !== null && <div>TPM {rate.tpm.toLocaleString()}</div>}
      {rate.rpm !== null && <div>RPM {rate.rpm.toLocaleString()}</div>}
    </TableCell>
  );
}

/** The limits of one team and of the signed-in user in it. */
export function TeamRateLimits({ team, member }: { team: Team; member: TeamMembership }) {
  const t = useTranslations("modelRateLimits");
  return (
    <LimitsCard
      title={t("teamTitle")}
      hint={t("teamHint")}
      columns={[t("col_team"), t("col_team_user")]}
      total={{ team: totalOf(team), team_user: totalOf(member) }}
      models={limitsInTeam(useMyRateLimits().data ?? [], team)}
      cells={(x) => (
        <>
          <RateCell rate={x.team} t={t} />
          <RateCell rate={x.team_user} t={t} />
        </>
      )}
    />
  );
}

/** The limits of the signed-in user's personal keys. LiteLLM's TPM and RPM of the user also count team keys, so they are not in here. */
export function MyRateLimits() {
  const t = useTranslations("modelRateLimits");
  return (
    <LimitsCard<Rate>
      title={t("mineTitle")}
      hint={t("mineHint")}
      columns={["TPM", "RPM"]}
      models={limitsOfUser(useMyRateLimits().data ?? [])}
      cells={(x) => (
        <>
          <TableCell>
            <Limit value={x.tpm} t={t} />
          </TableCell>
          <TableCell>
            <Limit value={x.rpm} t={t} />
          </TableCell>
        </>
      )}
    />
  );
}
