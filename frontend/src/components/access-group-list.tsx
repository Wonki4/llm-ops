"use client";

import { useTranslations } from "next-intl";
import { Loader2, Lock, Plus } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import type { AccessGroup } from "@/types";

export function AccessGroupList({ groups, loading, current, onSelect, onCreate }: { groups: AccessGroup[]; loading: boolean; current: string | undefined; onSelect: (name: string) => void; onCreate: () => void }) {
  const t = useTranslations("accessGroups");
  return (
    <Card className="h-fit">
      <CardHeader className="pb-3">
        <Button size="sm" className="w-full" onClick={onCreate} data-testid="access-group-new">
          <Plus className="size-3.5" />
          {t("newGroup")}
        </Button>
      </CardHeader>
      <CardContent className="space-y-1 p-2 pt-0">
        {loading && (
          <div className="flex justify-center py-6">
            <Loader2 className="size-5 animate-spin text-muted-foreground" />
          </div>
        )}
        {!loading && groups.length === 0 && <p className="px-2 py-6 text-center text-sm text-muted-foreground">{t("noGroups")}</p>}
        {groups.map((group) => (
          <button
            key={group.name}
            type="button"
            onClick={() => onSelect(group.name)}
            aria-current={current === group.name || undefined}
            className={cn("w-full rounded-md px-3 py-2 text-left transition-colors", current === group.name ? "bg-primary/10" : "hover:bg-accent")}
            data-testid="access-group-item"
          >
            <span className="flex items-baseline gap-1.5 text-sm font-medium">
              <span className="min-w-0 font-mono break-all">{group.name}</span>
              {group.is_default && (
                <Badge variant="outline" className="shrink-0" title={t("defaultBadgeHint")}>
                  {t("defaultBadge")}
                </Badge>
              )}
              {group.locked && <Lock className="size-3 shrink-0 self-center text-muted-foreground" />}
            </span>
            <span className="block text-xs text-muted-foreground">{t("groupCounts", { models: group.models.length, users: group.user_count })}</span>
          </button>
        ))}
      </CardContent>
    </Card>
  );
}
