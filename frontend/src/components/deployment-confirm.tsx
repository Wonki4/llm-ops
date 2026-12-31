"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Loader2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { lostWith } from "@/lib/deployment-effects";
import { callName, type RegistrationState } from "@/lib/serving-registrations";

interface Shown {
  model_name: string;
  litellm_model_name: string | null;
  registration_state: RegistrationState;
  router_stack_created?: boolean;
}

const Call = ({ dep }: { dep: Shown }) => <span className="font-mono text-foreground">{callName(dep)}</span>;

function Confirm({ title, effects, typed, action, pending = false, error, onConfirm, onClose }: {
  title: string; effects: ReactNode[]; typed?: string; action: string; pending?: boolean; error?: Error | null;
  onConfirm: () => void; onClose: () => void;
}) {
  const t = useTranslations("adminDeployments");
  const tc = useTranslations("common");
  const [text, setText] = useState("");
  const ready = !pending && (typed === undefined || text.trim() === typed);
  return (
    <Dialog open onOpenChange={(open) => { if (!open && !pending) onClose(); }}>
      <DialogContent data-testid="deployment-confirm">
        <form className="grid min-w-0 gap-4" onSubmit={(event) => { event.preventDefault(); if (ready) onConfirm(); }}>
          <DialogHeader>
            <DialogTitle className="pr-6 leading-snug break-keep [overflow-wrap:anywhere]">{title}</DialogTitle>
            <DialogDescription asChild>
              <ul className="list-disc space-y-1.5 pl-5 text-left [overflow-wrap:anywhere]">
                {effects.map((effect, i) => <li key={i}>{effect}</li>)}
              </ul>
            </DialogDescription>
          </DialogHeader>
          {typed !== undefined && (
            <div className="space-y-1.5">
              <Label htmlFor="confirm-name">{t("deleteType")}</Label>
              <Input id="confirm-name" autoComplete="off" spellCheck={false} placeholder={typed} value={text} onChange={(event) => setText(event.target.value)} />
            </div>
          )}
          {error && <p role="alert" className="text-sm text-destructive [overflow-wrap:anywhere]">{error.message}</p>}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={pending}>{tc("cancel")}</Button>
            <Button type="submit" variant="destructive" disabled={!ready}>
              {pending && <Loader2 className="size-3.5 animate-spin" />}
              {action}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Says what goes with the deployment. One that is called through LiteLLM asks for its name as well. */
export function DeleteDeploymentDialog({ dep, ...rest }: {
  dep: Shown; pending: boolean; error: Error | null; onConfirm: () => void; onClose: () => void;
}) {
  const t = useTranslations("adminDeployments");
  return (
    <Confirm
      {...rest}
      title={t("deleteTitle", { name: dep.model_name })}
      effects={[
        ...lostWith(dep).map((lost) => t.rich(`deleteLoses${lost}`, { call: () => <Call dep={dep} /> })),
        t("deleteForGood"),
      ]}
      typed={dep.registration_state === "registered" ? dep.model_name : undefined}
      action={t("deleteButton")}
    />
  );
}

/** Asked before the last replica goes. `pool` names one of the two pools of a P/D deployment. */
export function StopPodsDialog({ dep, pool, ...rest }: {
  dep: Shown; pool?: string; onConfirm: () => void; onClose: () => void;
}) {
  const t = useTranslations("adminDeployments");
  return (
    <Confirm
      {...rest}
      title={t("stopTitle", { name: pool ?? dep.model_name })}
      effects={[
        t(pool ? "stopPool" : "stopPods"),
        ...(dep.registration_state === "registered" ? [t.rich("stopRegistered", { call: () => <Call dep={dep} /> })] : []),
      ]}
      action={t("stopButton")}
    />
  );
}
