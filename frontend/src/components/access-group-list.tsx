"use client";

// The access groups in their order: the first one that sets a value counts for someone in several.

import { useState } from "react";
import { useTranslations } from "next-intl";
import { ArrowDown, ArrowUp, ArrowUpDown, Loader2, Lock, Plus } from "lucide-react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { useSaveAccessGroupOrder } from "@/hooks/use-api";
import { moved } from "@/lib/access-groups";
import { cn } from "@/lib/utils";
import type { AccessGroup } from "@/types";

function GroupName({ group, place }: { group: AccessGroup; place: number }) {
  const t = useTranslations("accessGroups");
  return (
    <span className="min-w-0 flex-1">
      <span className="flex items-baseline gap-1.5 text-sm font-medium">
        <span className="text-xs font-normal text-muted-foreground tabular-nums">{place}</span>
        <span className="min-w-0 font-mono break-all">{group.name}</span>
        {group.is_default && (
          <Badge variant="outline" className="shrink-0" title={t("defaultBadgeHint")}>
            {t("defaultBadge")}
          </Badge>
        )}
        {group.locked && <Lock className="size-3 shrink-0 self-center text-muted-foreground" />}
      </span>
      <span className="block text-xs text-muted-foreground">{t("groupCounts", { models: group.models.length, users: group.user_count })}</span>
    </span>
  );
}

export function AccessGroupList({ groups, loading, current, onSelect, onCreate }: { groups: AccessGroup[]; loading: boolean; current: string | undefined; onSelect: (name: string) => void; onCreate: () => void }) {
  const t = useTranslations("accessGroups");
  const tc = useTranslations("common");
  const save = useSaveAccessGroupOrder();
  const [order, setOrder] = useState<string[] | null>(null);
  const last = groups.find((g) => g.is_default)?.name ?? null;
  const names = groups.map((g) => g.name);
  const byName = new Map(groups.map((g) => [g.name, g]));
  const shown = order ? order.flatMap((name) => byName.get(name) ?? []) : groups;

  function submit(wanted: string[]) {
    if (wanted.join() === names.join()) return setOrder(null);
    save.mutate(wanted, {
      onSuccess: () => {
        toast.success(t("orderSaved"));
        setOrder(null);
      },
      onError: (e) => toast.error(e.message),
    });
  }

  return (
    <Card className="h-fit">
      <CardHeader className="gap-2 pb-3">
        {order ? (
          <p className="text-sm break-keep text-muted-foreground">{t("orderHint")}</p>
        ) : (
          <>
            <Button size="sm" className="w-full" onClick={onCreate} data-testid="access-group-new">
              <Plus className="size-3.5" />
              {t("newGroup")}
            </Button>
            {names.filter((name) => name !== last).length > 1 && (
              <Button size="sm" variant="outline" className="w-full" onClick={() => setOrder(names)}>
                <ArrowUpDown className="size-3.5" />
                {t("changeOrder")}
              </Button>
            )}
          </>
        )}
      </CardHeader>
      <CardContent className="space-y-1 p-2 pt-0">
        {loading && (
          <div className="flex justify-center py-6">
            <Loader2 className="size-5 animate-spin text-muted-foreground" />
          </div>
        )}
        {!loading && groups.length === 0 && <p className="px-2 py-6 text-center text-sm text-muted-foreground">{t("noGroups")}</p>}
        {shown.map((group, i) =>
          order ? (
            <div key={group.name} className="flex items-center gap-1 rounded-md px-3 py-2">
              <GroupName group={group} place={i + 1} />
              {group.name !== last &&
                ([-1, 1] as const).map((by) => (
                  <Button
                    key={by}
                    size="icon-sm"
                    variant="outline"
                    aria-label={t(by < 0 ? "moveUp" : "moveDown", { name: group.name })}
                    disabled={save.isPending || moved(order, group.name, by, last) === order}
                    onClick={() => setOrder(moved(order, group.name, by, last))}
                  >
                    {by < 0 ? <ArrowUp className="size-3.5" /> : <ArrowDown className="size-3.5" />}
                  </Button>
                ))}
            </div>
          ) : (
            <button
              key={group.name}
              type="button"
              onClick={() => onSelect(group.name)}
              aria-current={current === group.name || undefined}
              className={cn("flex w-full rounded-md px-3 py-2 text-left transition-colors", current === group.name ? "bg-primary/10" : "hover:bg-accent")}
              data-testid="access-group-item"
            >
              <GroupName group={group} place={i + 1} />
            </button>
          ),
        )}
        {order && (
          <div className="flex justify-end gap-2 p-2">
            <Button size="sm" variant="outline" disabled={save.isPending} onClick={() => setOrder(null)}>
              {tc("cancel")}
            </Button>
            <Button size="sm" disabled={save.isPending} onClick={() => submit(order)}>
              {save.isPending && <Loader2 className="size-3.5 animate-spin" />}
              {tc("save")}
            </Button>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
