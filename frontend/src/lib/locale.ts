"use client";

import { useLocale } from "next-intl";

/**
 * Returns the BCP-47 locale tag for the current portal locale.
 *
 * The portal stores locale as a short code (`ko` / `en`) but
 * `Intl` and `toLocaleString` want a full BCP-47 tag. Use this
 * inside components so what they write follows the language
 * switcher. Dates and durations are in `lib/format`.
 */
export function useLocaleTag(): "ko-KR" | "en-US" {
  const locale = useLocale();
  return locale === "ko" ? "ko-KR" : "en-US";
}
