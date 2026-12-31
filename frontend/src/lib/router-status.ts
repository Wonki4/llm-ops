/** How loud a state of Argo CD is shown: a fault, worth a look, as it should be, or nothing to say. */
export type Tone = "bad" | "attention" | "good" | "quiet";

export function healthTone(status: string): Tone {
  switch (status) {
    case "Healthy":
      return "good";
    case "Degraded":
    case "Missing":
      return "bad";
    case "Progressing":
    case "Suspended":
      return "attention";
    default:
      return "quiet";
  }
}

export function syncTone(status: string): Tone {
  return status === "OutOfSync" ? "attention" : "quiet";
}

/** For the message of a router. One whose state is not known says why it could not be read. */
export function routerTone(health = "Unknown", sync = "Unknown"): Tone {
  if (healthTone(health) === "bad") return "bad";
  return health === "Healthy" && sync === "Synced" ? "quiet" : "attention";
}
