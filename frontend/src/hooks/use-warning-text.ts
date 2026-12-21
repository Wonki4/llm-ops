"use client";

import { useTranslations } from "next-intl";

/** Text for a deployment `warnings` entry: `code` or `code:detail` with a storages message, else the raw text (a conversion reason). */
export function useWarningText(): (warning: string) => string {
  const ts = useTranslations("storages");
  return (w) => {
    const i = w.indexOf(":");
    const code = i < 0 ? w : w.slice(0, i);
    const claim = i < 0 ? "" : w.slice(i + 1);
    return ts.has(`warn_${code}`) ? ts(`warn_${code}`, { claim }) : w;
  };
}
