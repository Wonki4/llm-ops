"use client";

import { useTheme } from "next-themes";
import { useTranslations } from "next-intl";

import { DropdownMenuLabel, DropdownMenuRadioGroup, DropdownMenuRadioItem } from "@/components/ui/dropdown-menu";

/** The theme part of the account menu. It renders only once the menu opens, so never on the server. */
export function ThemeToggle() {
  const { theme, setTheme } = useTheme();
  const t = useTranslations("theme");

  return (
    <DropdownMenuRadioGroup value={theme} onValueChange={setTheme} aria-label={t("title")}>
      <DropdownMenuLabel className="text-xs text-muted-foreground">{t("title")}</DropdownMenuLabel>
      {(["light", "dark", "system"] as const).map(value => (
        <DropdownMenuRadioItem key={value} value={value}>{t(value)}</DropdownMenuRadioItem>
      ))}
    </DropdownMenuRadioGroup>
  );
}
