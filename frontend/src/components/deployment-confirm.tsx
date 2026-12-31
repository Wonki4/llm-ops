"use client";

import { useTranslations } from "next-intl";

import { ConfirmDialog } from "@/components/confirm-dialog";
import { lostWith } from "@/lib/deployment-effects";
import { callName, type RegistrationState } from "@/lib/serving-registrations";

interface Shown {
  model_name: string;
  litellm_model_name: string | null;
  registration_state: RegistrationState;
  router_stack_created?: boolean;
}

const Call = ({ dep }: { dep: Shown }) => <span className="font-mono text-foreground">{callName(dep)}</span>;

/** Says what goes with the deployment. One that is called through LiteLLM asks for its name as well. */
export function DeleteDeploymentDialog({ dep, ...rest }: {
  dep: Shown; pending: boolean; error: Error | null; onConfirm: () => void; onClose: () => void;
}) {
  const t = useTranslations("adminDeployments");
  const ta = useTranslations("ask");
  return (
    <ConfirmDialog
      {...rest}
      title={t("deleteTitle", { name: dep.model_name })}
      lines={[
        ...lostWith(dep).map((lost) => t.rich(`deleteLoses${lost}`, { call: () => <Call dep={dep} /> })),
        ta("forGood"),
      ]}
      typed={dep.registration_state === "registered" ? { label: t("deleteType"), text: dep.model_name } : undefined}
      action={t("deleteAction")}
    />
  );
}

/** Asked before the last replica goes. `pool` names one of the two pools of a P/D deployment. */
export function StopPodsDialog({ dep, pool, ...rest }: {
  dep: Shown; pool?: string; onConfirm: () => void; onClose: () => void;
}) {
  const t = useTranslations("adminDeployments");
  return (
    <ConfirmDialog
      {...rest}
      title={t("stopTitle", { name: pool ?? dep.model_name })}
      lines={[
        t(pool ? "stopPool" : "stopPods"),
        ...(dep.registration_state === "registered" ? [t.rich("stopRegistered", { call: () => <Call dep={dep} /> })] : []),
      ]}
      action={t("stopButton")}
    />
  );
}
