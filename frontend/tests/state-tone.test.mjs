import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const read = (path) => readFile(new URL(path, import.meta.url), "utf8");
const { outputText } = ts.transpileModule(await read("../src/lib/state-tone.ts"), { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { TONES, TONE_STYLES, podTone, routerTone, toneOf } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);
const messages = Object.fromEntries(await Promise.all(["ko", "en"].map(async (tag) => [tag, JSON.parse(await read(`../messages/${tag}.json`))])));

test("one meaning has one color on every screen", () => {
  const same = {
    good: [["deployment", "Ready"], ["health", "Healthy"], ["benchmark", "succeeded"], ["validation", "succeeded"], ["validation", "selected"], ["request", "approved"], ["volume", "Bound"]],
    busy: [["deployment", "Updating"], ["deployment", "Pending"], ["health", "Progressing"], ["benchmark", "running"], ["validation", "running"], ["validation", "measuring"], ["validation", "cancelling"], ["boost", "active"]],
    attention: [["request", "pending"], ["sync", "OutOfSync"], ["validation", "awaiting_input"]],
    bad: [["deployment", "Failed"], ["deployment", "Unhealthy"], ["deployment", "Missing"], ["health", "Degraded"], ["health", "Missing"], ["benchmark", "failed"], ["validation", "not_started"], ["request", "rejected"], ["volume", "Lost"]],
    quiet: [["deployment", "Stopped"], ["health", "Suspended"], ["benchmark", "pending"], ["benchmark", "cancelled"], ["validation", "queued"], ["validation", "cancelled"], ["validation", "skipped"], ["request", "cancelled"], ["boost", "reverted"]],
  };
  for (const [tone, states] of Object.entries(same)) for (const [kind, state] of states) assert.equal(toneOf(kind, state), tone, `${kind} ${state}`);
});

test("a state nobody has named yet stays quiet", () => {
  for (const state of ["", "SomethingNew", "constructor"]) assert.equal(toneOf("deployment", state), "quiet");
});

test("a pod is good only when all its containers are ready", () => {
  assert.equal(podTone("Running", 2, 2), "good");
  assert.equal(podTone("Running", 1, 2), "busy");
  for (const status of ["ContainerCreating", "PodInitializing", "Terminating"]) assert.equal(podTone(status, 0, 1), "busy", status);
  for (const status of ["Pending", "Succeeded", "Completed"]) assert.equal(podTone(status, 0, 1), "quiet", status);
  for (const status of ["CrashLoopBackOff", "ImagePullBackOff", "OOMKilled", "Error", "Failed"]) assert.equal(podTone(status, 0, 1), "bad", status);
});

test("the message of a router is as loud as the worst it says", () => {
  assert.equal(routerTone("Degraded", "Synced"), "bad");
  assert.equal(routerTone("Healthy", "OutOfSync"), "attention");
  assert.equal(routerTone("Healthy", "Synced"), "quiet");
});

test("a message of a router whose state could not be read is worth a look", () => {
  assert.equal(routerTone("Unknown", "Unknown"), "attention");
  assert.equal(routerTone("Healthy", "Unknown"), "attention");
});

test("every state has a name in both languages", () => {
  const where = {
    deployment: (m, x) => m.states.deployment[x],
    health: (m, x) => m.states.health[x],
    sync: (m, x) => m.states.sync[x],
    check: (m, x) => m.states.check[x],
    benchmark: (m, x) => m.benchmarkStatus[x],
    validation: (m, x) => m.recipeValidation[`status_${x}`] ?? m.recipeValidation[`phase_${x}`],
    request: (m, x) => m.personalRequests[`status_${x}`],
    volume: (m, x) => m.storages[`status_${x}`],
    boost: (m, x) => m.teamDetail[`boostStatus${x[0].toUpperCase()}${x.slice(1)}`],
  };
  assert.deepEqual(Object.keys(where).sort(), Object.keys(TONES).sort());
  for (const [kind, name] of Object.entries(where)) {
    for (const state of Object.keys(TONES[kind])) {
      for (const [tag, m] of Object.entries(messages)) assert.ok(name(m, state), `${tag}: ${kind} ${state}`);
      assert.match(name(messages.ko, state), /[가-힣]/, `${kind} ${state} is not Korean`);
    }
  }
});

test("one state has one word in Korean", () => {
  const ko = messages.ko;
  assert.equal(new Set([ko.requests.statusPending, ko.adminRequests.statusPending, ko.personalRequests.status_pending, ko.teamsDiscover.filterPending]).size, 1);
  assert.equal(new Set([ko.benchmarkStatus.queued, ko.benchmarkStatus.pending, ko.recipeValidation.status_queued]).size, 1);
  assert.equal(new Set([ko.benchmarkStatus.cancelled, ko.recipeValidation.status_cancelled, ko.personalRequests.status_cancelled, ko.teamDetail.boostStatusCancelled]).size, 1);
});

test("a Korean text calls a state by the name on the badge", () => {
  // The columns of the pod table are those of `kubectl get pods`.
  const kept = new Set(["adminDeployments.podReady"]);
  const walk = (node, path) => {
    if (typeof node !== "string") return Object.entries(node).forEach(([key, value]) => walk(value, path ? `${path}.${key}` : key));
    if (!kept.has(path)) assert.doesNotMatch(node, /\b(Ready|Updating|Pending|Unhealthy|Stopped|Failed|Missing|Healthy|Degraded|Progressing|Suspended|Synced|OutOfSync|Bound|Lost)\b/, path);
  };
  walk(messages.ko, "");
});

test("no screen paints or prints a state on its own", async () => {
  // Pods keep the words of `kubectl get pods`: operators search for them.
  const kept = new Set(["components/workload-pods.tsx"]);
  const src = new URL("../src/", import.meta.url);
  for (const file of (await readdir(src, { recursive: true })).filter((name) => name.endsWith(".tsx"))) {
    const code = await readFile(new URL(file, src), "utf8");
    assert.ok(!/<Badge [^>]*?variant=\{[^}]*(?:status|health|=== "(?:Ready|Bound|active)")/i.test(code), `${file}: a badge picks its look from a state`);
    assert.ok(kept.has(file) || !/>\s*\{(?:\w+\.)+(?:status|health|sync)\}/.test(code), `${file}: a state is printed as the server words it`);
    assert.ok(!/>\s*(?:Ready|Updating|Pending|Stopped|Failed|Unhealthy|Missing|Running|Healthy|Degraded|Synced)\s*</.test(code), `${file}: the name of a state is written into the screen`);
  }
});

// ── Can the pale badges be read? ──────────────────────────────

const theme = await read("../node_modules/tailwindcss/theme.css");
const css = await read("../src/app/globals.css");
function rgb(lightness, chroma, hue) {
  const a = chroma * Math.cos((hue * Math.PI) / 180);
  const b = chroma * Math.sin((hue * Math.PI) / 180);
  const l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (lightness - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ].map((x) => Math.min(1, Math.max(0, x)));
}
const encode = (x) => (x <= 0.0031308 ? 12.92 * x : 1.055 * x ** (1 / 2.4) - 0.055);
const decode = (x) => (x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
const over = (top, ground, share) => top.map((x, i) => decode(share * encode(x) + (1 - share) * encode(ground[i])));
const light = ([r, g, b]) => 0.2126 * r + 0.7152 * g + 0.0722 * b;
const contrast = (x, y) => (Math.max(light(x), light(y)) + 0.05) / (Math.min(light(x), light(y)) + 0.05);

for (const [mode, selector] of [["light", ":root"], ["dark", "\\.dark"]]) {
  test(`the text of every badge can be read in the ${mode} theme`, () => {
    const block = css.match(new RegExp(`^${selector} \\{([^}]*)\\}`, "m"))[1];
    const own = Object.fromEntries([...block.matchAll(/--([\w-]+): oklch\(([\d.]+) ([\d.]+) ([\d.]+)\);/g)].map(([, name, l, c, h]) => [name, rgb(+l, +c, +h)]));
    const paint = (name) => {
      if (own[name]) return own[name];
      const [, l, c, h] = theme.match(new RegExp(`--color-${name}: oklch\\(([\\d.]+)% ([\\d.]+) ([\\d.]+)\\);`));
      return rgb(l / 100, +c, +h);
    };
    for (const [tone, classes] of Object.entries(TONE_STYLES)) {
      const pick = (what) => (mode === "dark" && classes.match(new RegExp(`dark:${what}-([\\w-]+)(?:/(\\d+))?`))) || classes.match(new RegExp(`(?<!:)\\b${what}-([\\w-]+)(?:/(\\d+))?`));
      const [, ground, share] = pick("bg");
      const under = share ? over(paint(ground), own.card, share / 100) : paint(ground);
      const value = contrast(paint(pick("text")[1]), under);
      assert.ok(value >= 4.5, `${tone}: ${value.toFixed(2)}`);
    }
  });
}
