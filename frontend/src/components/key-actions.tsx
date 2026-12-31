"use client";

import { useState } from "react";
import { Check, Copy, Loader2, Trash2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";
import { useDeleteKey, useRevealKey } from "@/hooks/use-api";
import { copyText } from "@/lib/clipboard";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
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
      title={t("copyTitle")}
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

/** Deletes a key, and tells when it is still there. `deleting` is the key that is being deleted. */
export function useRemoveKey() {
  const t = useTranslations("keys");
  const { mutateAsync } = useDeleteKey();
  const [deleting, setDeleting] = useState<string | null>(null);

  async function remove(token: string) {
    setDeleting(token);
    try {
      await mutateAsync(token);
    } catch (error) {
      toast.error(t("deleteFailed"), { description: error instanceof Error ? error.message : undefined });
    } finally {
      setDeleting((now) => (now === token ? null : now));
    }
  }
  return { remove, deleting };
}

export function DeleteKeyDialog({
  keyItem,
  onDelete,
  isDeleting,
}: {
  keyItem: ApiKey;
  onDelete: (keyHash: string) => void;
  isDeleting: boolean;
}) {
  const t = useTranslations("keys");
  const tc = useTranslations("common");

  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button variant="ghost" size="icon-xs" className="text-destructive hover:text-destructive">
          <Trash2 className="size-3.5" />
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("deleteTitle")}</DialogTitle>
          <DialogDescription>
            &quot;{keyItem.key_alias || keyItem.token.slice(0, 8)}&quot; {t("deleteDescription")}
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <DialogClose asChild>
            <Button variant="outline">{tc("cancel")}</Button>
          </DialogClose>
          <Button
            variant="destructive"
            disabled={isDeleting}
            onClick={() => onDelete(keyItem.token)}
          >
            {isDeleting && <Loader2 className="size-4 animate-spin" />}
            {tc("delete")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
