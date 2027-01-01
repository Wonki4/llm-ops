"use client";

import { useState } from "react";

import { modelIconSources } from "@/lib/model-icons";

/**
 * Small model icon: the one set in the catalog, otherwise the logo of the model's maker (see lib/model-icons.ts).
 * Renders nothing when there is none or none of them loads: callers always show the model name alongside it.
 */
export function ModelIcon({
  iconUrl,
  provider,
  modelName,
  size = 20,
  className = "",
}: {
  iconUrl?: string | null;
  provider?: string | null;
  modelName?: string | null;
  size?: number;
  className?: string;
}) {
  const [failed, setFailed] = useState<string[]>([]);
  const src = modelIconSources(iconUrl, provider, modelName).find((source) => !failed.includes(source));
  if (!src) return null;
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={src}
      alt=""
      width={size}
      height={size}
      style={{ width: size, height: size }}
      className={`shrink-0 rounded object-contain ${className}`}
      onError={() => setFailed((sources) => [...sources, src])}
    />
  );
}
