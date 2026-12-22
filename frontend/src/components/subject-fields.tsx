"use client";

import { Pencil, Trash2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAdminUsers, useDiscoverTeams, useModels } from "@/hooks/use-api";
import { useDebounced } from "@/hooks/use-debounced";
import type { RateLimitScope, RateLimitSubject } from "@/lib/model-rate-limits";

// What the rules for rate limits and for budgets have in common: whom they are for.

export const EVERYONE: RateLimitSubject = { team_id: "", user_id: "", key_hash: "" };

export type RuleTarget = RateLimitSubject & { model: string; scope: RateLimitScope };

interface Named {
  id: string;
  name: string;
}

export interface TargetChoices {
  /** Fields the page already decides. */
  fixed: Partial<RuleTarget>;
  scopes: RateLimitScope[];
  teams?: Named[];
  keys?: Named[];
}

type Texts = ReturnType<typeof useTranslations<"modelRateLimits">>;

/** The person, team or key a rule is about. */
export function targetName(
  x: { scope: RateLimitScope; user_id: string; team_id: string; team_alias: string | null; key_hash: string; key_alias: string | null },
  t: Texts,
) {
  const team = x.team_alias || x.team_id;
  if (x.scope === "key") return x.key_hash ? x.key_alias || `${x.key_hash.slice(0, 12)}…` : t("eachKey");
  if (x.scope === "team") return team || t("eachTeam");
  if (x.scope === "team_user") return `${team} · ${x.user_id || t("eachMember")}`;
  return x.user_id || t("eachUser");
}

const wantsTeam = (scope: RateLimitScope) => scope === "team" || scope === "team_user";
const wantsUser = (scope: RateLimitScope) => scope === "user" || scope === "team_user";
/** A rule for a team's member without a person is the rule for every member of the team. */
const memberOptional = (target: RuleTarget, fixed: Partial<RuleTarget>) => target.scope === "team_user" && fixed.user_id === undefined;

/** What is still missing, as a text. ``search`` is what stands in the search field for a person. */
export function missingInTarget(target: RuleTarget, fixed: Partial<RuleTarget>, search: string) {
  if (!target.model.trim()) return "needsModel";
  if (wantsTeam(target.scope) && !target.team_id) return "needsTeam";
  if (wantsUser(target.scope) && !target.user_id && !memberOptional(target, fixed)) return "needsUser";
  // Saved like this, a rule meant for one person would be everyone's in the team.
  if (wantsUser(target.scope) && !target.user_id && search.trim()) return "needsPick";
  return target.scope === "key" && !target.key_hash ? "needsKey" : null;
}

/** The target without what was filled in for another scope. */
export function cleanTarget({ model, scope, team_id, user_id, key_hash }: RuleTarget): RuleTarget {
  return {
    model: model.trim(),
    scope,
    team_id: wantsTeam(scope) ? team_id : "",
    user_id: wantsUser(scope) ? user_id : "",
    key_hash: scope === "key" ? key_hash : "",
  };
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

function PickOne({ id, label, value, options, onPick }: { id: string; label: string; value: string; options: Named[]; onPick: (id: string) => void }) {
  return (
    <div className="space-y-1">
      <Label htmlFor={id}>{label}</Label>
      <FormSelect id={id} value={value} onValueChange={onPick}>
        {options.map((x) => (
          <FormSelectItem key={x.id} value={x.id}>
            {x.name}
          </FormSelectItem>
        ))}
      </FormSelect>
    </div>
  );
}

export function ModelInput({ value, onChange, disabled }: { value: string; onChange: (model: string) => void; disabled?: boolean }) {
  const t = useTranslations("modelRateLimits");
  const models = useModels();
  return (
    <div className="space-y-1">
      <Label htmlFor="limit-model">{t("model")}</Label>
      <Input id="limit-model" list="limit-models" value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)} />
      <datalist id="limit-models">
        {models.data?.map((m) => <option key={m.model_name} value={m.model_name} />)}
      </datalist>
    </div>
  );
}

/** The scope of a new exception, and its team, person or key where the page does not decide them. */
export function SubjectFields({
  target,
  choices,
  onChange,
  search,
  onSearch,
  scopeLabel,
}: {
  target: RuleTarget;
  choices: TargetChoices;
  onChange: (part: Partial<RuleTarget>) => void;
  search: string;
  onSearch: (text: string) => void;
  scopeLabel: string;
}) {
  const t = useTranslations("modelRateLimits");
  const allTeams = useDiscoverTeams();
  const { fixed } = choices;
  const teams = choices.teams ?? allTeams.data?.map((x) => ({ id: x.team_id, name: x.team_alias || x.team_id })) ?? [];
  return (
    <>
      <div className="space-y-1">
        <Label htmlFor="limit-scope">{scopeLabel}</Label>
        <FormSelect id="limit-scope" value={target.scope} onValueChange={(v) => onChange({ scope: v as RateLimitScope })}>
          {choices.scopes.map((s) => (
            <FormSelectItem key={s} value={s}>
              {t(`scope_${s}`)}
            </FormSelectItem>
          ))}
        </FormSelect>
        <p className="text-xs text-muted-foreground">{t(`scopeHint_${target.scope}`)}</p>
      </div>
      {wantsTeam(target.scope) && fixed.team_id === undefined && (
        <PickOne id="limit-team" label={t("scope_team")} value={target.team_id} options={teams} onPick={(team_id) => onChange({ team_id })} />
      )}
      {wantsUser(target.scope) && fixed.user_id === undefined && (
        <div className="space-y-1">
          <Label htmlFor="limit-user">{t("person")}</Label>
          <UserPicker id="limit-user" value={target.user_id} onPick={(user_id) => onChange({ user_id })} search={search} onSearch={onSearch} t={t} />
          {memberOptional(target, fixed) && <p className="text-xs text-muted-foreground">{t("memberOptional")}</p>}
        </div>
      )}
      {target.scope === "key" && (
        <PickOne id="limit-key" label={t("scope_key")} value={target.key_hash} options={choices.keys ?? []} onPick={(key_hash) => onChange({ key_hash })} />
      )}
    </>
  );
}

interface Remove {
  isPending: boolean;
  mutate: (id: string, options: { onSuccess: () => void; onError: (e: Error) => void }) => void;
}

/** Change a rule, and remove it where that affects no one else. */
export function RuleActions({ name, change, onEdit, ruleId, remove, removeConfirm }: { name: string; change: string; onEdit: () => void; ruleId?: string; remove: Remove; removeConfirm: string }) {
  const t = useTranslations("modelRateLimits");
  function confirmRemove() {
    if (!ruleId || !window.confirm(removeConfirm)) return;
    remove.mutate(ruleId, { onSuccess: () => toast.success(t("removed")), onError: (e) => toast.error(e.message) });
  }
  return (
    <div className="flex justify-end gap-1">
      <Button variant="ghost" size="icon" aria-label={change} onClick={onEdit}>
        <Pencil className="size-3.5" />
      </Button>
      {ruleId && (
        <Button variant="ghost" size="icon" aria-label={t("removeOf", { name })} disabled={remove.isPending} onClick={confirmRemove}>
          <Trash2 className="size-3.5" />
        </Button>
      )}
    </div>
  );
}
