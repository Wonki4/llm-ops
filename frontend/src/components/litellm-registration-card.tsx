"use client";

import { useState } from "react";
import { Loader2, RefreshCw, Save } from "lucide-react";
import { toast } from "sonner";
import { useTranslations } from "next-intl";

import { useRegisterDeployment, useUnregisterDeployment, useUpdateDeploymentLitellmName } from "@/hooks/use-api";
import { useWarningText } from "@/hooks/use-warning-text";
import { callName } from "@/lib/serving-registrations";
import type { ModelDeployment } from "@/types";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { DeploymentRegisterDialog } from "@/components/deployment-register-dialog";
import { ServingApiBaseEditor } from "@/components/model-api-base-editor";

/**
 * How the deployment is registered in LiteLLM: the name callers use (editable,
 * may be shared with other deployments) and what LiteLLM sends the server.
 * Renaming drops the old LiteLLM entry; the reconciler registers the new name once the
 * deployment is Ready, but only when it was registered or a registration request stands.
 * Re-register fixes an entry in place. A first registration asks for the prices in its dialog.
 */
export function LitellmRegistrationCard({ dep }: { dep: ModelDeployment }) {
  const t = useTranslations("adminDeployments");
  const warningText = useWarningText();
  const [draft, setDraft] = useState(dep.litellm_model_name ?? "");
  const [asking, setAsking] = useState(false);
  const rename = useUpdateDeploymentLitellmName(dep.id);
  const registerDeployment = useRegisterDeployment(dep.id);
  const unregister = useUnregisterDeployment(dep.id);
  const hasEntry = !!dep.litellm_model_id;
  const canUnregister = dep.registration_state === "registered" || dep.registration_state === "requested";
  const next = draft.trim() || null;
  const changed = next !== (dep.litellm_model_name ?? null);

  function save() {
    if (dep.litellm_model_id && !confirm(t("litellmRenameConfirm", { name: next ?? dep.model_name }))) return;
    rename.mutate(next, {
      onSuccess: (saved) => {
        const kept = saved.warnings?.find((warning) => warning.startsWith("entry_not_replaced:"));
        if (kept) toast.warning(warningText(kept));
        else toast.success(t(saved.registration_state === "none" ? "litellmRenameSaved" : "litellmRenameSuccess"));
      },
      onError: (e) => toast.error(e instanceof Error ? e.message : String(e)),
    });
  }

  function register() {
    if (!hasEntry) return setAsking(true);
    if (!confirm(t("litellmReregisterConfirm"))) return;
    registerDeployment.mutate({}, {
      onSuccess: () => toast.success(t("litellmReregisterSuccess")),
      onError: (e) => toast.error(e instanceof Error ? e.message : String(e)),
    });
  }

  function unregisterNow() {
    if (!confirm(t("litellmUnregisterConfirm", { name: callName(dep) }))) return;
    unregister.mutate(undefined, {
      onSuccess: () => toast.success(t("litellmUnregisterSuccess")),
      onError: (e) => toast.error(e instanceof Error ? e.message : String(e)),
    });
  }

  return (
    <Card data-testid="litellm-registration">
      <CardHeader className="flex flex-row items-center justify-between gap-2 space-y-0">
        <CardTitle className="text-base">{t("litellmSection")}</CardTitle>
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm" variant="outline" onClick={register}
            disabled={(hasEntry && dep.status !== "Ready") || registerDeployment.isPending}
            title={hasEntry && dep.status !== "Ready" ? t("litellmReregisterNeedsReady") : undefined}
            data-testid="litellm-reregister"
          >
            {registerDeployment.isPending ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
            {t(hasEntry ? "litellmReregister" : "litellmRegister")}
          </Button>
          {canUnregister && (
            <Button
              size="sm" variant="outline" onClick={unregisterNow} disabled={unregister.isPending}
              data-testid="litellm-unregister"
            >
              {unregister.isPending && <Loader2 className="size-3.5 animate-spin" />}
              {t("litellmUnregister")}
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {dep.litellm_model_id && <ServingApiBaseEditor modelId={dep.litellm_model_id} modelName={dep.litellm_model_name || dep.model_name} />}
        <div className="space-y-1">
          <label htmlFor={`litellm-name-${dep.id}`} className="text-xs text-muted-foreground">{t("litellmName")}</label>
          <div className="flex flex-col gap-2 sm:flex-row">
            <Input
              id={`litellm-name-${dep.id}`} className="font-mono" value={draft} placeholder={dep.model_name}
              onChange={(e) => setDraft(e.target.value)}
            />
            <Button size="sm" onClick={save} disabled={!changed || rename.isPending} data-testid="litellm-name-save">
              {rename.isPending ? <Loader2 className="size-3.5 animate-spin" /> : <Save className="size-3.5" />}
              {t("litellmNameSave")}
            </Button>
          </div>
          <p className="text-xs text-muted-foreground">{t("litellmNameHint")}</p>
        </div>
        {dep.litellm_model && (
          <div className="space-y-1">
            <div className="text-xs text-muted-foreground">{t("litellmServedAs")}</div>
            <div className="font-mono text-sm break-all">{dep.litellm_model}</div>
          </div>
        )}
      </CardContent>
      <DeploymentRegisterDialog dep={asking ? dep : null} onClose={() => setAsking(false)} />
    </Card>
  );
}
