"use client";

// The access group everybody gets: at the first login, and once for the people there are when it is saved with the box ticked.

import { useState } from "react";
import { useTranslations } from "next-intl";
import Link from "next/link";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { FormSelect, FormSelectItem } from "@/components/ui/form-select";
import { Label } from "@/components/ui/label";
import { useAccessGroups, useDefaultAccessGroup, useDefaultGroupPreview, useSaveDefaultAccessGroup } from "@/hooks/use-api";

const groupsPage = (group?: string) => `/admin/access-groups${group ? `?group=${encodeURIComponent(group)}` : ""}`;

/** How many people would get the group now, and who keeps what they have. */
function WhoGetsIt({ group }: { group: string }) {
  const t = useTranslations("defaultAccess");
  const { data, error } = useDefaultGroupPreview(group);
  if (error)
    return (
      <p role="alert" className="text-destructive">
        {error.message}
      </p>
    );
  if (!data) return <p aria-busy="true">…</p>;
  const { gives, has_all, has_none, outside_keys } = data;
  return (
    <>
      <p className="font-medium text-foreground">{gives ? t("gives", { count: gives }) : t("givesNobody")}</p>
      {has_all > 0 && has_none > 0 && <p>{t("keepsBoth", { all: has_all, none: has_none })}</p>}
      {has_all > 0 && !has_none && <p>{t("keepsAll", { count: has_all })}</p>}
      {has_none > 0 && !has_all && <p>{t("keepsNone", { count: has_none })}</p>}
      {outside_keys > 0 && <p>{t("keepsOutside", { count: outside_keys })}</p>}
    </>
  );
}

/** `names` are the groups with a model. The saved one may have lost its models since. */
function DefaultGroupForm({ saved, names }: { saved: string | null; names: string[] }) {
  const t = useTranslations("defaultAccess");
  const tc = useTranslations("common");
  const save = useSaveDefaultAccessGroup();
  const [group, setGroup] = useState(saved);
  const [ticked, setTicked] = useState(false);
  const empty = group !== null && !names.includes(group);
  const giveNow = group !== null && !empty && ticked;

  function submit() {
    save.mutate(
      { group, give_now: giveNow },
      {
        onSuccess: ({ given }) => {
          toast.success(giveNow ? t("savedGiven", { count: given }) : t("saved"));
          setTicked(false);
        },
        onError: (e) => toast.error(e.message),
      },
    );
  }

  return (
    <CardContent className="space-y-4 text-sm break-keep">
      <div className="space-y-2">
        <Label htmlFor="default-group">{t("group")}</Label>
        <FormSelect
          id="default-group"
          className="w-full sm:max-w-xs"
          value={group ?? ""}
          placeholder={t("none")}
          disabled={save.isPending}
          onValueChange={(name) => {
            setGroup(name || null);
            // Whoever is here already would not get another group by itself.
            setTicked(!!name && name !== saved);
          }}
        >
          <FormSelectItem value="">{t("none")}</FormSelectItem>
          {(saved === null || names.includes(saved) ? names : [...names, saved]).map((name) => (
            <FormSelectItem key={name} value={name}>
              {name}
            </FormSelectItem>
          ))}
        </FormSelect>
        <div className="space-y-1 text-xs text-muted-foreground">
          {group === null && <p>{t("noneHint")}</p>}
          {group !== null && (
            <p>{t.rich(empty ? "emptyGroup" : "changeModels", { link: (text) => <Link className="underline" href={groupsPage(group)}>{text}</Link> })}</p>
          )}
          {saved !== null && group !== saved && <p>{t("keepsOld", { name: saved })}</p>}
          {!names.length && (
            <p>{t.rich("noGroups", { link: (text) => <Link className="underline" href={groupsPage()}>{text}</Link> })}</p>
          )}
        </div>
      </div>
      {group !== null && !empty && (
        <div className="flex items-start gap-3">
          <input id="give-now" type="checkbox" className="mt-1" checked={ticked} disabled={save.isPending} onChange={(e) => setTicked(e.target.checked)} />
          <div className="space-y-1">
            <Label htmlFor="give-now">{t("giveNow")}</Label>
            {giveNow && (
              <div className="space-y-0.5 text-xs text-muted-foreground" role="status">
                <WhoGetsIt group={group} />
              </div>
            )}
          </div>
        </div>
      )}
      <div className="flex justify-end">
        <Button onClick={submit} disabled={save.isPending || (group === saved && !giveNow)}>
          {save.isPending && <Loader2 className="size-4 animate-spin" />}
          {tc("save")}
        </Button>
      </div>
    </CardContent>
  );
}

export function DefaultGroupCard() {
  const t = useTranslations("defaultAccess");
  const saved = useDefaultAccessGroup();
  const groups = useAccessGroups();
  const error = saved.error ?? groups.error;
  return (
    <Card data-testid="default-group">
      <CardHeader>
        <CardTitle className="text-base">{t("title")}</CardTitle>
        <CardDescription className="break-keep">{t("hint")}</CardDescription>
      </CardHeader>
      {error && (
        <CardContent role="alert" className="text-sm text-destructive">
          {error.message}
        </CardContent>
      )}
      {!error && (!saved.data || !groups.data) && (
        <CardContent aria-busy="true" className="flex justify-center">
          <Loader2 className="size-5 animate-spin text-muted-foreground" />
        </CardContent>
      )}
      {saved.data && groups.data && <DefaultGroupForm key={saved.data.group ?? ""} saved={saved.data.group} names={groups.data.groups.filter((g) => g.models.length).map((g) => g.name)} />}
    </Card>
  );
}
