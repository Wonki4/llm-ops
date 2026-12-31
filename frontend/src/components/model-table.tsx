import { pricePerMillion } from "@/lib/model-pricing";
import Link from "next/link";
import { useState } from "react";
import { Copy, Check } from "lucide-react";
import { useTranslations } from "next-intl";

import { useLocaleTag } from "@/lib/locale";
import { copyText } from "@/lib/clipboard";
import { ModelIcon } from "@/components/model-icon";
import { ModalityValue } from "@/components/model-modality";
import { ModelStatusBadge } from "@/components/model-status-badge";
import { Badge } from "@/components/ui/badge";
import { AccessGroupBadges } from "@/components/access-group-badges";
import { accessGroupsOf } from "@/lib/access-groups";
import { notCallable } from "@/lib/model-rows";
import { cn } from "@/lib/utils";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { ModelStatus, ModelWithCatalog, ModelCatalog } from "@/types";

// A row pairs the model name (as the team/source lists it) with its merged
// catalog/litellm record, which is null when the name has no deployed/catalog match.
export type ModelTableRow = { name: string; model: ModelWithCatalog | null; groups?: string[] };

const STATUS_OPTIONS: { value: ModelStatus }[] = [
  { value: "testing" },
  { value: "prerelease" },
  { value: "lts" },
  { value: "deprecating" },
  { value: "deprecated" },
];

const STATUS_INDEX: Record<ModelStatus, number> = {
  testing: 0,
  prerelease: 1,
  lts: 2,
  deprecating: 3,
  deprecated: 4,
};

/** Context window = max input tokens (falling back to max tokens), as "N tok". */
function formatContext(model: ModelWithCatalog | null): string {
  const info = model?.litellm_info?.model_info;
  const ctx = info?.max_input_tokens ?? info?.max_tokens ?? null;
  return ctx != null ? `${ctx.toLocaleString()} tok` : "-";
}

function formatDate(dateStr: string | null | undefined, localeTag: string): string {
  if (!dateStr) return "-";
  return new Date(dateStr).toLocaleDateString(localeTag, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
}

function getNextTransition(catalog: ModelCatalog | null): { date: string; status: ModelStatus } | null {
  if (!catalog?.status_schedule) return null;

  const today = new Date();
  today.setHours(0, 0, 0, 0);

  const currentStatusIndex = STATUS_INDEX[catalog.status];
  let nextDate: string | null = null;
  let nextStatus: ModelStatus | null = null;
  let nextTimestamp = Number.POSITIVE_INFINITY;

  for (const { value } of STATUS_OPTIONS) {
    if (STATUS_INDEX[value] <= currentStatusIndex) continue;

    const dateStr = catalog.status_schedule[value];
    if (!dateStr) continue;

    const parsed = new Date(`${dateStr}T00:00:00`);
    const timestamp = parsed.getTime();

    if (Number.isNaN(timestamp) || parsed <= today) continue;
    if (timestamp < nextTimestamp) {
      nextTimestamp = timestamp;
      nextDate = dateStr;
      nextStatus = value;
    }
  }

  return nextDate && nextStatus ? { date: nextDate, status: nextStatus } : null;
}

/** The model is announced in the catalog, and calls to it fail until it is registered in LiteLLM. */
export function NotCallableBadge() {
  const t = useTranslations("modelsDashboard");
  return (
    <Badge variant="outline" className="text-muted-foreground">
      {t("byTeam.notCallable")}
    </Badge>
  );
}

function PriceCell({ perToken }: { perToken: number | null | undefined }) {
  return (
    <TableCell className="text-right font-mono text-xs text-muted-foreground">
      {perToken == null ? "—" : pricePerMillion(perToken)}
    </TableCell>
  );
}

/**
 * Shared model table. What belongs together shares a cell in two lines, so that the table fits beside a list on a
 * small laptop: modalities and access groups under the name, the next transition under the status.
 */
export function ModelTable({
  rows,
  showCopyName = false,
}: {
  rows: ModelTableRow[];
  showCopyName?: boolean;
}) {
  const t = useTranslations("modelsDashboard");
  const tms = useTranslations("modelStatus");
  const localeTag = useLocaleTag();
  const [copiedName, setCopiedName] = useState<string | null>(null);

  async function copyName(value: string) {
    // copyText falls back to execCommand on plain HTTP, where navigator.clipboard is undefined.
    if (!(await copyText(value))) return;
    setCopiedName(value);
    setTimeout(() => setCopiedName((c) => (c === value ? null : c)), 1500);
  }

  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead rowSpan={2} className="min-w-[200px]">{t("table.modelName")}</TableHead>
          <TableHead rowSpan={2}>{t("table.status")}</TableHead>
          <TableHead colSpan={3} scope="colgroup" className="h-auto pt-2 pb-0 text-right text-xs font-normal text-muted-foreground">
            {t("table.price")}
          </TableHead>
          <TableHead rowSpan={2} className="text-right">{t("table.context")}</TableHead>
        </TableRow>
        <TableRow>
          <TableHead className="h-auto pt-1 pb-2 text-right">{t("table.priceInput")}</TableHead>
          <TableHead className="h-auto pt-1 pb-2 text-right">{t("table.priceOutput")}</TableHead>
          <TableHead className="h-auto pt-1 pb-2 text-right">{t("table.priceCacheRead")}</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map(({ name, model, groups = accessGroupsOf(model) }) => {
          const info = model?.litellm_info?.model_info;
          const next = getNextTransition(model?.catalog ?? null);
          return (
            <TableRow key={name}>
              <TableCell className="whitespace-normal">
                <div className="flex items-center gap-1">
                  {model ? (
                    <Link
                      href={`/models/${model.model_name.split("/").map(encodeURIComponent).join("/")}`}
                      className="flex min-w-0 items-center gap-2 text-left hover:underline"
                    >
                      <ModelIcon
                        iconUrl={model.catalog?.icon_url}
                        provider={model.litellm_info?.model_info?.litellm_provider}
                        modelName={model.model_name}
                      />
                      <div className={cn("min-w-0 text-sm font-medium wrap-anywhere", notCallable({ model }) && "text-muted-foreground")}>
                        {model.catalog?.display_name ?? model.model_name}
                      </div>
                    </Link>
                  ) : (
                    <div className="flex min-w-0 items-center gap-2">
                      <ModelIcon modelName={name} />
                      <div className="min-w-0 text-sm font-medium text-muted-foreground wrap-anywhere">
                        {name}
                      </div>
                    </div>
                  )}
                  {showCopyName && (
                    <button
                      type="button"
                      onClick={() => copyName(model?.model_name ?? name)}
                      title={t("table.copyName")}
                      aria-label={t("table.copyName")}
                      className="shrink-0 rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
                    >
                      {copiedName === (model?.model_name ?? name) ? (
                        <Check className="size-3.5 text-green-600" />
                      ) : (
                        <Copy className="size-3.5" />
                      )}
                    </button>
                  )}
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 empty:hidden" data-testid="model-details">
                  {!model && (
                    <Badge variant="outline" className="text-[10px] px-1.5 py-0 text-muted-foreground">
                      {t("byTeam.notDeployed")}
                    </Badge>
                  )}
                  {notCallable({ model }) && <NotCallableBadge />}
                  {model?.litellm_info && <ModalityValue info={model.litellm_info.model_info} size="size-3.5" />}
                  <AccessGroupBadges groups={groups} />
                </div>
              </TableCell>
              <TableCell>
                {model?.catalog ? (
                  <ModelStatusBadge status={model.catalog.status} />
                ) : (
                  <span className="text-xs text-muted-foreground">-</span>
                )}
                {next && (
                  <div className="mt-1 text-xs text-muted-foreground" title={t("table.nextTransition")} data-testid="next-transition">
                    {formatDate(next.date, localeTag)} {tms(next.status)}
                  </div>
                )}
              </TableCell>
              <PriceCell perToken={info?.input_cost_per_token} />
              <PriceCell perToken={info?.output_cost_per_token} />
              <PriceCell perToken={info?.cache_read_input_token_cost} />
              <TableCell className="text-right font-mono text-xs text-muted-foreground">
                {formatContext(model)}
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}
