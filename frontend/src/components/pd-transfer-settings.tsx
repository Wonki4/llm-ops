"use client";

import { useTranslations } from "next-intl";

import type { PdConfig } from "@/types";
import { Input } from "@/components/ui/input";
import { Area, Field } from "@/components/engine-args-fields";
import { FormCard, FormSection } from "@/components/form-section";
import { DEFAULT_NIXL_PORT } from "@/lib/pd-serving";

/**
 * What a P/D recipe sets outside the llm-d router features: the router's ingress class and the
 * NIXL plumbing that pools without their own P/D settings share. Chart, images and the sidecar
 * image come from the llm-d release chosen at deploy time.
 */
export function PdTransferSettings({
  value, onChange, kvExtraText, onKvExtraChange, poolsHaveSettings, kvExtraError,
}: {
  value: PdConfig;
  onChange: (patch: Partial<PdConfig>) => void;
  kvExtraText: string;
  onKvExtraChange: (v: string) => void;
  /** Both pools carry P/D settings: their own --kv-transfer-config / NIXL port win over the shared ones here. */
  poolsHaveSettings?: boolean;
  kvExtraError?: string;
}) {
  const t = useTranslations("servingRecipes");
  return (
    <FormCard data-testid="pd-transfer-settings">
      <FormSection title={t("pdIngressSection")}>
        <Field id="pd-ingress-class" label={t("pdIngressClass")} hint={t("pdIngressClassHint")}>
          <Input
            id="pd-ingress-class" className="w-40 font-mono" placeholder="nginx" value={value.router?.ingress_class ?? ""}
            onChange={(e) => onChange({ router: { ...(value.router ?? {}), ingress_class: e.target.value || null } })}
          />
        </Field>
      </FormSection>
      <FormSection title={t("pdKvSection")} hint={poolsHaveSettings ? t("pdKvFromPoolSettings") : undefined}>
        {!poolsHaveSettings && (
          <>
            <Field id="pd-nixl-port" label={t("pdNixlPort")}>
              <Input
                id="pd-nixl-port" type="number" min={1024} max={65535} step={1} className="w-28"
                value={value.nixl_port ?? DEFAULT_NIXL_PORT}
                onChange={(e) => onChange({ nixl_port: e.target.value === "" ? DEFAULT_NIXL_PORT : Number(e.target.value) })}
              />
            </Field>
            <Field id="pd-kv-extra" label={t("pdKvExtra")} hint={t("pdKvExtraHint")} error={kvExtraError}>
              <Area id="pd-kv-extra" error={kvExtraError} rows={3} value={kvExtraText} onChange={onKvExtraChange} placeholder={'{"kv_buffer_device": "cuda"}'} />
            </Field>
          </>
        )}
      </FormSection>
    </FormCard>
  );
}
