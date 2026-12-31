// What a state means to the person who reads it. One meaning has one color on every screen.

/** As it should be, being worked on, somebody's turn, a fault, or nothing to do: waiting, stopped, over. */
export type Tone = "good" | "busy" | "attention" | "bad" | "quiet";

export const TONE_STYLES: Record<Tone, string> = {
  good: "bg-green-100 text-green-800 dark:bg-green-900/30 dark:text-green-400",
  busy: "bg-blue-100 text-blue-800 dark:bg-blue-900/30 dark:text-blue-400",
  attention: "bg-yellow-100 text-yellow-800 dark:bg-yellow-900/30 dark:text-yellow-400",
  bad: "bg-red-100 text-red-800 dark:bg-red-900/30 dark:text-red-400",
  quiet: "bg-neutral-100 text-neutral-600 dark:bg-neutral-800 dark:text-neutral-300",
};

/** Every state the servers send, by what it is the state of. */
export const TONES = {
  deployment: { Ready: "good", Updating: "busy", Pending: "busy", Stopped: "quiet", Failed: "bad", Unhealthy: "bad", Missing: "bad" },
  // Argo CD: how a router is, and whether the cluster has what was asked for.
  health: { Healthy: "good", Progressing: "busy", Suspended: "quiet", Degraded: "bad", Missing: "bad", Unknown: "quiet" },
  sync: { Synced: "quiet", OutOfSync: "attention", Unknown: "quiet" },
  benchmark: { pending: "quiet", queued: "quiet", provisioning: "busy", running: "busy", succeeded: "good", failed: "bad", cancelled: "quiet" },
  // Validation jobs, their candidates and the attempts of these.
  validation: {
    queued: "quiet", running: "busy", awaiting_input: "attention", cancelling: "busy", succeeded: "good", failed: "bad", cancelled: "quiet",
    validating: "busy", revalidating: "busy", passed: "good", selected: "good", skipped: "quiet", not_started: "bad",
    preflight: "busy", applying: "busy", scheduling: "busy", starting: "busy", smoke: "busy", measuring: "busy", publishing: "busy", collecting: "busy", cleaning: "busy",
  },
  // What is looked at before a validation starts; the rest is looked at when it runs.
  check: { ready: "good", pending: "quiet" },
  request: { pending: "attention", approved: "good", rejected: "bad", cancelled: "quiet", expired: "quiet" },
  boost: { active: "busy", pending: "quiet", reverted: "quiet", cancelled: "quiet" },
  volume: { Bound: "good", Pending: "attention", Lost: "bad", missing: "bad", error: "bad" },
} satisfies Record<string, Record<string, Tone>>;

export type StateKind = keyof typeof TONES;

/** The tone of a state; one nobody has named yet stays quiet. */
export function toneOf(kind: StateKind, state: string): Tone {
  const tones: Record<string, Tone> = TONES[kind];
  return Object.hasOwn(tones, state) ? tones[state] : "quiet";
}

const PODS: Record<string, Tone> = {
  Pending: "quiet", Succeeded: "quiet", Completed: "quiet",
  ContainerCreating: "busy", PodInitializing: "busy", Terminating: "busy",
};

/** The tone of a pod by the word of `kubectl get pods`; most words it has are reasons why the pod does not run. */
export function podTone(status: string, ready: number, containers: number): Tone {
  if (status === "Running") return ready === containers ? "good" : "busy";
  return Object.hasOwn(PODS, status) ? PODS[status] : "bad";
}

/** For the message of a router. One whose state is not known says why it could not be read. */
export function routerTone(health = "Unknown", sync = "Unknown"): Tone {
  if (toneOf("health", health) === "bad") return "bad";
  return health === "Healthy" && sync === "Synced" ? "quiet" : "attention";
}
