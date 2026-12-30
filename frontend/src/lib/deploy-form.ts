/** A field of the deploy form that has to be filled in or corrected. */
export type DeployField = "release" | "model" | "namespace" | "gpu" | "host";

/** The fields that keep the form from being sent, in the order in which they stand on the screen. */
export function toFix(form: {
  releaseId: string | null;
  modelName: string;
  namespaceInvalid: boolean;
  gpuTypeMissing: boolean;
  ingressHost: string;
}): DeployField[] {
  const open: Record<DeployField, boolean> = {
    release: !form.releaseId,
    model: !form.modelName.trim(),
    namespace: form.namespaceInvalid,
    gpu: form.gpuTypeMissing,
    host: !form.ingressHost.trim(),
  };
  return (Object.keys(open) as DeployField[]).filter((field) => open[field]);
}

/** Why a form without open fields cannot be sent. The screen says it beside the button. */
export type DeployHold = "features" | "storage" | "preview" | "checking";

export function holdOf(state: {
  featuresMissing: boolean;
  storageBlocked: boolean;
  previewFailed: boolean;
  checking: boolean;
}): DeployHold | null {
  if (state.featuresMissing) return "features";
  if (state.storageBlocked) return "storage";
  if (state.previewFailed) return "preview";
  return state.checking ? "checking" : null;
}
