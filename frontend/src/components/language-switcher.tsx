"use client";

import { useTransition } from "react";
import { useRouter } from "next/navigation";
import { useLocale, useTranslations } from "next-intl";
import { useQueryClient } from "@tanstack/react-query";

import { DropdownMenuLabel, DropdownMenuRadioGroup, DropdownMenuRadioItem } from "@/components/ui/dropdown-menu";
import { apiFetch } from "@/lib/api";
import type { Locale } from "@/types";

const COOKIE_NAME = "locale";
const COOKIE_MAX_AGE = 60 * 60 * 24 * 365;

const OPTIONS: { value: Locale; label: string }[] = [
  { value: "ko", label: "한국어" },
  { value: "en", label: "English" },
];

function writeLocaleCookie(locale: string) {
  document.cookie = `${COOKIE_NAME}=${encodeURIComponent(locale)}; path=/; max-age=${COOKIE_MAX_AGE}; SameSite=Lax`;
}

/** The language part of the account menu. */
export function LanguageSwitcher() {
  const current = useLocale();
  const router = useRouter();
  const queryClient = useQueryClient();
  const [pending, startTransition] = useTransition();
  const t = useTranslations("sidebar");

  const change = (next: Locale) => {
    if (next === current || pending) return;
    startTransition(async () => {
      try {
        await apiFetch<{ locale: string }>("/api/me/locale", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ locale: next }),
        });
        writeLocaleCookie(next);
        await queryClient.invalidateQueries({ queryKey: ["me"] });
        router.refresh();
      } catch {
        // Swallow — user can retry. Avoid a noisy toast.
      }
    });
  };

  return (
    <DropdownMenuRadioGroup value={current} onValueChange={next => change(next as Locale)} aria-label={t("language")}>
      <DropdownMenuLabel className="text-xs text-muted-foreground">{t("language")}</DropdownMenuLabel>
      {OPTIONS.map(({ value, label }) => (
        <DropdownMenuRadioItem key={value} value={value} lang={value} disabled={pending}>{label}</DropdownMenuRadioItem>
      ))}
    </DropdownMenuRadioGroup>
  );
}
