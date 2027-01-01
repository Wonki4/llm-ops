"use client";

import { useState } from "react";
import { Check, Copy, Trash2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";
import { useDeleteKey, useRevealKey } from "@/hooks/use-api";
import { copyText } from "@/lib/clipboard";
import { useAsk } from "@/components/confirm-dialog";
import { Button } from "@/components/ui/button";
import type { ApiKey } from "@/types";

/** Row actions shared by the key lists (all my keys, personal keys). */

export function maskKey(token: string): string {
  if (token.length <= 8) return token;
  return token.slice(0, 8) + "...";
}

/** Reveals the key and copies it. */
export function CopyKeyButton({ token }: { token: string }) {
  const t = useTranslations("keys");
  const reveal = useRevealKey();
  const [copied, setCopied] = useState(false);

  return (
    <Button
      variant="ghost"
      size="icon-xs"
      aria-label={t("copyTitle")}
      disabled={reveal.isPending}
      onClick={() => {
        reveal.mutate(token, {
          onSuccess: async (res) => {
            // The copy runs after the reveal round trip; the browser can refuse it
            // by then (slow response, Safari), so only report what really happened.
            if (!(await copyText(res.key))) {
              toast.error(t("copyError"));
              return;
            }
            setCopied(true);
            toast.success(t("copySuccess"));
            setTimeout(() => setCopied(false), 2000);
          },
          onError: (err) => toast.error(err instanceof Error ? err.message : t("copyError")),
        });
      }}
    >
      {copied ? <Check className="size-3.5 text-green-600" /> : <Copy className="size-3.5" />}
    </Button>
  );
}

/** Asks, then deletes the key. */
export function DeleteKeyButton({ apiKey }: { apiKey: ApiKey }) {
  const t = useTranslations("ask");
  const ask = useAsk();
  const { mutateAsync } = useDeleteKey();
  const name = apiKey.key_alias || apiKey.token.slice(0, 8);
  const label = t("deleteKey.action");
  return (
    <Button
      variant="ghost"
      size="icon-xs"
      className="text-destructive hover:text-destructive"
      aria-label={`${name} ${label}`}
      title={label}
      onClick={() => ask("deleteKey", { name }, () => mutateAsync(apiKey.token))}
    >
      <Trash2 className="size-3.5" />
    </Button>
  );
}
