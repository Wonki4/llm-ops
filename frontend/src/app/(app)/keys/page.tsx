"use client";


import { Fragment, useState, useMemo } from "react";
import Link from "next/link";
import { useMyKeys, useMyTeams, useDeleteKey, useMe } from "@/hooks/use-api";
import { CopyKeyButton, DeleteKeyDialog, maskKey } from "@/components/key-actions";
import { KeyLimitCell, KeyLimitsRow, useKeyLimits } from "@/components/model-rate-limits";
import {
  Card,
  CardContent,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Plus,
  AlertCircle,
  RefreshCw,
  Key,
  Search,
} from "lucide-react";
import { useTranslations } from "next-intl";
import { useLocaleTag, parseServerDate } from "@/lib/locale";

/* ── helpers (same as team detail page) ── */

function formatDate(dateStr: string, localeTag: string): string {
  return parseServerDate(dateStr).toLocaleDateString(localeTag, {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

/* ── Page ── */

export default function AllKeysPage() {
  const localeTag = useLocaleTag();
  const { data: keys, isLoading, isError, error, refetch } = useMyKeys();
  const { data: teams } = useMyTeams();
  const deleteKeyMutation = useDeleteKey();
  const limitsOf = useKeyLimits();
  const [deletingKeyId, setDeletingKeyId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [teamFilter, setTeamFilter] = useState<string>("all");
  const t = useTranslations("keys");
  const tc = useTranslations("common");

  // Build team name lookup
  const teamNameMap = useMemo(() => {
    const map = new Map<string, string>();
    teams?.forEach((t) => map.set(t.team_id, t.team_alias));
    return map;
  }, [teams]);

  // Unique team IDs from keys for filter dropdown
  const { data: me } = useMe();
  const hasPersonal = useMemo(() => (keys ?? []).some((k) => k.personal), [keys]);
  const keyTeamIds = useMemo(() => {
    if (!keys) return [];
    const ids = new Set<string>();
    keys.forEach((k) => {
      if (k.team_id) ids.add(k.team_id);
    });
    return Array.from(ids);
  }, [keys]);

  // Filtered keys
  const filteredKeys = useMemo(() => {
    if (!keys) return [];
    return keys.filter((k) => {
      // Team filter ("personal" = team-less keys)
      if (teamFilter === "personal" ? !!k.team_id : teamFilter !== "all" && k.team_id !== teamFilter) return false;
      // Search filter (alias, key name, key token prefix)
      if (searchQuery) {
        const q = searchQuery.toLowerCase();
        const alias = (k.key_alias || "").toLowerCase();
        const name = (k.key_name || "").toLowerCase();
        const token = k.token.toLowerCase();
        if (!alias.includes(q) && !name.includes(q) && !token.includes(q)) return false;
      }
      return true;
    });
  }, [keys, teamFilter, searchQuery]);

  const handleDeleteKey = (keyHash: string) => {
    setDeletingKeyId(keyHash);
    deleteKeyMutation.mutate(keyHash, {
      onSettled: () => setDeletingKeyId(null),
    });
  };

  if (isLoading) {
    return (
      <div className="space-y-6">
        <div className="h-8 w-48 animate-pulse rounded bg-muted" />
        <div className="h-4 w-32 animate-pulse rounded bg-muted" />
        <div className="h-64 w-full animate-pulse rounded-xl bg-muted" />
      </div>
    );
  }

  if (isError) {
    return (
      <div className="space-y-6">
        <h1 className="text-2xl font-bold">{t("title")}</h1>
        <div className="flex flex-col items-center gap-4 rounded-xl border border-destructive/20 bg-destructive/5 p-8">
          <AlertCircle className="size-10 text-destructive" />
          <p className="text-sm text-destructive">
            {t("loadError")}{" "}
            {error?.message ?? tc("unknownError")}
          </p>
          <Button variant="outline" size="sm" onClick={() => refetch()}>
            <RefreshCw className="size-4" />
            {tc("retry")}
          </Button>
        </div>
      </div>
    );
  }

  const allKeys = keys ?? [];
  const rows = filteredKeys.map((key) => ({ key, limits: limitsOf(key) }));

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold flex items-center gap-2">
            <Key className="size-6" />
            {t("title")}
          </h1>
          <p className="text-sm text-muted-foreground mt-1">
            {t("subtitle")}
          </p>
          {(me?.tpm_limit != null || me?.rpm_limit != null) && (
            <p className="mt-1 text-xs text-muted-foreground" data-testid="user-limits" title={t("userLimitsHint")}>
              {t("userLimitsTitle")}: TPM {me?.tpm_limit?.toLocaleString() ?? "-"} · RPM {me?.rpm_limit?.toLocaleString() ?? "-"}
            </p>
          )}
        </div>
        <Button asChild size="sm">
          <Link href="/keys/new">
            <Plus className="size-4" />
            {t("createKey")}
          </Link>
        </Button>
      </div>

      {/* Summary cards */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">{t("allKeys")}</CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-2xl font-bold">{allKeys.length}</p>
          </CardContent>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">{t("teamCount")}</CardTitle>
          </CardHeader>
          <CardContent>
            <p className="text-2xl font-bold">{keyTeamIds.length}</p>
          </CardContent>
        </Card>
      </div>

      {/* Filters */}
      <div className="flex items-center gap-3">
        <div className="relative flex-1 max-w-xs">
          <Search className="absolute left-2.5 top-2.5 size-4 text-muted-foreground" />
          <Input
            placeholder={t("searchPlaceholder")}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="pl-9"
          />
        </div>
        <Select value={teamFilter} onValueChange={setTeamFilter}>
          <SelectTrigger className="w-48">
            <SelectValue placeholder={t("teamFilter")} />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">{t("allTeams")}</SelectItem>
            {hasPersonal && <SelectItem value="personal">{t("filterPersonal")}</SelectItem>}
            {keyTeamIds.map((tid) => (
              <SelectItem key={tid} value={tid}>
                {teamNameMap.get(tid) || tid.slice(0, 12) + "..."}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {/* Keys table */}
      {filteredKeys.length === 0 ? (
        <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed p-8">
          <Key className="size-8 text-muted-foreground" />
          <p className="text-sm text-muted-foreground">
            {allKeys.length === 0
              ? t("empty")
              : t("emptySearch")}
          </p>
          {allKeys.length === 0 && (
            <Button asChild variant="outline" size="sm">
              <Link href="/keys/new">
                <Plus className="size-4" />
                {t("createFirst")}
              </Link>
            </Button>
          )}
        </div>
      ) : (
        <div className="rounded-md border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("colAlias")}</TableHead>
                <TableHead>{t("colKey")}</TableHead>
                <TableHead>{t("colTeam")}</TableHead>
                <TableHead className="hidden lg:table-cell">TPM</TableHead>
                <TableHead className="hidden lg:table-cell">RPM</TableHead>
                <TableHead>{t("colCreatedAt")}</TableHead>
                <TableHead className="w-12" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map(({ key, limits }) => (
                <Fragment key={key.token}>
                  <TableRow className={limits.length > 0 ? "border-0 hover:bg-transparent" : undefined}>
                    <TableCell className="font-medium">
                      {key.key_alias || "-"}
                    </TableCell>
                    <TableCell>
                      <div className="flex items-center gap-1">
                        <span className="font-mono text-xs text-muted-foreground">{maskKey(key.token)}</span>
                        <CopyKeyButton token={key.token} />
                      </div>
                    </TableCell>
                    <TableCell>
                      {key.team_id ? (
                        <Link
                          href={`/teams/${key.team_id}`}
                          className="text-sm text-primary hover:underline"
                        >
                          {teamNameMap.get(key.team_id) || key.team_id.slice(0, 12) + "..."}
                        </Link>
                      ) : key.personal ? (
                        <Link href="/personal?tab=keys" data-testid="personal-key-badge">
                          <Badge variant="outline" className="gap-1 text-[11px] hover:bg-muted">
                            {t("personalBadge")}
                          </Badge>
                        </Link>
                      ) : (
                        <span className="text-xs text-muted-foreground">-</span>
                      )}
                    </TableCell>
                    <TableCell className="hidden lg:table-cell text-sm text-muted-foreground">
                      <KeyLimitCell total={key.tpm_limit} limits={limits} />
                    </TableCell>
                    <TableCell className="hidden lg:table-cell text-sm text-muted-foreground">
                      <KeyLimitCell total={key.rpm_limit} limits={limits} />
                    </TableCell>
                    <TableCell className="text-sm text-muted-foreground">
                      {formatDate(key.created_at, localeTag)}
                    </TableCell>
                    <TableCell>
                      <DeleteKeyDialog
                        keyItem={key}
                        onDelete={handleDeleteKey}
                        isDeleting={deletingKeyId === key.token}
                      />
                    </TableCell>
                  </TableRow>
                  <KeyLimitsRow limits={limits} colSpan={7} />
                </Fragment>
              ))}
            </TableBody>
          </Table>
        </div>
      )}

      {rows.some((x) => x.limits.length > 0) && <p className="text-xs text-muted-foreground">{t("modelLimitsHint")}</p>}
    </div>
  );
}
