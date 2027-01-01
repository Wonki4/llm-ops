"use client";

import { useState } from "react";
import { Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";

import { useDeploymentRegistration, useModels, useRegisterDeployment } from "@/hooks/use-api";
import { useDebounced } from "@/hooks/use-debounced";
import { draftOf, registrationPrices, type PriceDraft } from "@/lib/registration-prices";
import { callName } from "@/lib/serving-registrations";
import type { ModelDeployment } from "@/types";
import { RegistrationPriceFields } from "@/components/registration-price-fields";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

/** Registers a portal deployment in LiteLLM under a call name and at prices the person can change. */
export function DeploymentRegisterDialog({
  dep,
  onClose,
}: {
  dep: ModelDeployment | null;
  onClose: () => void;
}) {
  const t = useTranslations("portalModels");
  const tc = useTranslations("adminDeployments");
  const common = useTranslations("common");
  const models = useModels();
  const [name, setName] = useState("");
  const [typed, setTyped] = useState<PriceDraft | null>(null); // null = the saved prices, as they are
  const [error, setError] = useState<string | null>(null);

  // Reset the form whenever a different deployment is targeted (state adjusted during render, as in
  // ExternalServingRegisterDialog).
  const [prevId, setPrevId] = useState<string | null>(null);
  if ((dep?.id ?? null) !== prevId) {
    setPrevId(dep?.id ?? null);
    if (dep) {
      setName(callName(dep));
      setTyped(null);
      setError(null);
    }
  }

  const trimmed = name.trim();
  const settled = useDebounced(trimmed, 300);
  const status = useDeploymentRegistration(dep?.id ?? null, settled);
  const register = useRegisterDeployment(dep?.id ?? "");
  const info = status.data;
  const saved = info?.saved_prices_per_million_tokens ?? null;
  const { prices, wrong } = registrationPrices(typed, saved);

  const submit = () => {
    setError(null);
    register.mutate({ name: trimmed || null, prices }, {
      onSuccess: (answer) => {
        onClose();
        toast.success(t(answer.registration_state === "registered" ? "registerRequested" : "registerWaiting"));
      },
      onError: (e: Error) => setError(tc("registerFailed", { message: e.message })),
    });
  };

  return (
    <Dialog open={!!dep} onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto" data-testid="deployment-register-dialog">
        <DialogHeader>
          <DialogTitle>{t("deploymentRegisterTitle")}</DialogTitle>
          <DialogDescription>{t("deploymentRegisterDesc", { name: dep?.model_name ?? "" })}</DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          <div className="space-y-2">
            <Label htmlFor="deployment-register-name">{t("deploymentRegisterName")}</Label>
            <Input
              id="deployment-register-name" className="font-mono" list="deployment-register-names"
              value={name} onChange={(e) => setName(e.target.value)} data-testid="register-name"
            />
            <datalist id="deployment-register-names">
              {(models.data ?? []).map(m => <option key={m.model_name} value={m.model_name} />)}
            </datalist>
          </div>
          {info && <RegistrationPriceFields draft={typed ?? draftOf(saved)} wrong={wrong} onChange={setTyped} />}
          {status.isPending && <p role="status" className="text-sm text-muted-foreground">{common("loading")}</p>}
          {status.isError && <p role="alert" className="text-sm text-destructive">{status.error.message}</p>}
          {!!info?.saved_access_groups?.length && (
            <p className="text-sm">{t("deploymentRegisterGroups", { groups: info.saved_access_groups.join(", ") })}</p>
          )}
          {info && <dl className="space-y-2 text-sm">
            <div>
              <dt className="text-xs text-muted-foreground">{t("deploymentRegisterModel")}</dt>
              <dd className="font-mono break-all">{info.litellm_model ?? "-"}</dd>
            </div>
            <div>
              <dt className="text-xs text-muted-foreground">{t("deploymentRegisterBase")}</dt>
              <dd className="font-mono break-all">{info.api_base ?? "-"}</dd>
            </div>
          </dl>}
          {!!info?.same_name_connections && info.same_name_connections > 0 && (
            <p className="text-sm text-amber-700 dark:text-amber-400">{t("deploymentRegisterShared", { count: info.same_name_connections })}</p>
          )}
          {info && info.ready === false && (
            <p className="text-sm text-amber-700 dark:text-amber-400">{t("deploymentRegisterWaits", { reason: info.reason ?? "" })}</p>
          )}
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>{tc("cancel")}</Button>
          <Button onClick={submit} disabled={!dep || !info || wrong || register.isPending} data-testid="register-submit">
            {register.isPending && <Loader2 className="size-4 animate-spin" />}
            {tc("submitRegister")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
