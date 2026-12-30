// The model board as the server gives it, and what the screen works out from it: which cells and lines a group has,
// what lies on the path of a cell, and how large a place each deployment has on the map of the GPUs.
//
// "Item" is a name for what a cell stands for: "called:glm", "model:glm", "unit:<id>", "pool:<id>".

export type Pool = {
  id: string; cluster_id: string; cluster: string | null; type: string | null; resource: string;
  used: number;
  /** null: that is not known, because the nodes cannot be seen. */
  total: number | null; free: number | null; most_free: number | null; unusable: number | null;
  partial: boolean; late: boolean;
};
type PodTrouble = "waiting" | "crash" | "image" | "slow";
/** What an engine says. null: it does not say that. */
export type Numbers = { kv: number | null; running: number | null; waiting: number | null; rpm: number | null };
/** How busy GPUs are, from 0 to 1: the average of those that are known, and the highest one of the last days. */
export type Busy = { now: number | null; known: number; high: number | null };
export type Usage = {
  now: Numbers; pools: Record<string, Busy>;
  /** Prefill and Decode each have highs of their own: they may be from different times. */
  parts: { role: "prefill" | "decode" | null; now: Numbers; high: Numbers; pools: Record<string, Busy> }[];
};
type Role = { role: "prefill" | "decode"; name: string; ready: number; desired: number | null; per_pod: number };
/** A deployment, or the two of Prefill and Decode as one. */
export type Unit = {
  id: string; name: string; cluster_id: string; cluster: string | null; ns: string; engine: string | null;
  ready: number | null; desired: number | null; per_pod: number;
  gpus: Record<string, number>; waiting: Record<string, number>;
  troubles: { kind: PodTrouble; count: number; pods: { name: string; message: string }[] }[];
  roles: Role[]; deployment_id: string | null; temporary: boolean; service: boolean; gone: boolean; late: boolean;
  usage?: Usage | null;
};
export type FallbackKind = "error" | "context" | "policy";
export type Fallback = { kind: FallbackKind; to: string[] };
export type Model = {
  name: string; listed: boolean; units: string[]; providers: string[]; unknown: number; addresses: string[]; dead: boolean;
  same_address: number; routers_down: string[]; fallbacks: Fallback[];
};
type Step = { up_to: number | null; model: string };
/** A name that is answered by another model: an alias has `to`, a rule has `text`. */
export type Called = { name: string; to: string | null; text: Step[] | null; media: Step[] | null; fallbacks: Fallback[] };
export type Group = {
  id: string; called: Called[]; models: Model[]; units: Unit[]; gpus: Record<string, number>;
  /** Of a long list those that only tell that there is more of the same. Names, and ids of deployments. */
  folded: { called: string[]; models: string[]; units: string[] };
};
export type Problem = {
  kind: "no_ready" | "no_router" | "queue" | PodTrouble | "dead_address" | "missing_model" | "no_name";
  item: string | null; name: string | null; more: number; count: number;
  target: string | null; via: "rule" | "alias" | "fallback" | null; group: string | null;
};
export type Late = { source: string; name: string | null; seen_at: string | null; error: string | null };
/** Whether the usage of a cluster is known. "none": it is not connected with its Prometheus. */
export type UsageSource = {
  cluster_id: string; name: string | null; state: "read" | "late" | "settings" | "none"; seen_at: string | null; error: string | null;
  days: number | null;
};
/** GPUs of a deployment that did hardly anything for a week. `group` is null where there is nothing to open. */
export type Idle = {
  unit: string; group: string | null; name: string; ns: string; pool: string; gpus: number; util: number | null; rpm: number | null;
  note: "fallback" | "no_name" | "unlinked" | null;
};
export type Board = {
  read_at: string | null; late: Late[]; clusters: { id: string; name: string | null }[]; pools: Pool[]; problems: Problem[]; groups: Group[];
  folded: {
    single: Group[]; cloud: { provider: string; models: string[] }[]; unknown: { name: string; addresses: string[] }[];
    unlinked: Unit[]; others: Unit[];
  };
  fallbacks_for_all: Fallback[];
  /** A backend from before the usage was known has neither. */
  usage?: UsageSource[]; idle?: Idle[];
};

export const sum = (of: Record<string, number>) => Object.values(of).reduce((all, n) => all + n, 0);

/** A deployment that nobody calls, drawn like a group. */
export const alone = (unit: Unit): Group => ({ id: unit.id, called: [], models: [], units: [unit], gpus: unit.gpus, folded: { called: [], models: [], units: [] } });

const ofModels = (board: Board) => [...board.groups, ...board.folded.single].flatMap((group) => group.units).concat(board.folded.unlinked);
export const everyUnit = (board: Board) => [...ofModels(board), ...board.folded.others];

/** How busy the GPUs of a pool are that these deployments hold: the average of the `known` ones. */
export function busy(units: Unit[], pool: string): { util: number | null; known: number; held: number } {
  let all = 0, known = 0, held = 0;
  for (const { gpus, usage } of units) {
    const of = usage?.pools[pool];
    held += gpus[pool] ?? 0;
    if (!of || of.now === null) continue;
    all += of.now * of.known;
    known += of.known;
  }
  return { util: known ? all / known : null, known, held };
}

export function problemsBy(problems: Problem[]): Record<string, Problem[]> {
  const found: Record<string, Problem[]> = {};
  for (const problem of problems) if (problem.item) (found[problem.item] ??= []).push(problem);
  return found;
}

// ─── Search ─────────────────────────────────────────────────

/** Only what fits the search and the cluster. A group stays whole, so that nothing seems to lead nowhere. */
export function narrowed(board: Board, term: string, cluster: string): Board {
  const wanted = term.trim().toLowerCase();
  const place = board.clusters.some((c) => c.id === cluster) ? cluster : "";
  if (!wanted && !place) return board;
  const says = (...names: string[]) => !wanted || names.some((name) => name.toLowerCase().includes(wanted));
  const here = (units: Unit[]) => !place || units.some((unit) => unit.cluster_id === place);
  const groups = (of: Group[]) =>
    of.filter((g) => here(g.units) && says(...g.called.map((c) => c.name), ...g.models.map((m) => m.name), ...g.units.map((u) => u.name)));
  const units = (of: Unit[]) => of.filter((unit) => here([unit]) && says(unit.name));
  const { folded } = board;
  const kept = groups(board.groups);
  const pools = board.pools.filter((pool) => !place || pool.cluster_id === place);
  const found: Board = {
    ...board,
    pools,
    problems: board.problems.filter((problem) => kept.some((group) => group.id === problem.group)),
    groups: kept,
    folded: {
      single: groups(folded.single),
      cloud: place ? [] : folded.cloud
        .map(({ provider, models }) => ({ provider, models: says(provider) ? models : models.filter((name) => says(name)) }))
        .filter((of) => of.models.length),
      unknown: place ? [] : folded.unknown.filter((model) => says(model.name)),
      unlinked: units(folded.unlinked),
      others: units(folded.others),
    },
  };
  const left = new Set(everyUnit(found).map((unit) => unit.id));
  return { ...found, idle: board.idle?.filter((line) => left.has(line.unit) && pools.some((pool) => pool.id === line.pool)) };
}

// ─── What is open ───────────────────────────────────────────

/** `group` is where the details are shown. null: under the bars at the top. */
export type Opened = { item: string; group: string | null };

const itemsIn = (group: Group) => [
  ...group.called.map((c) => `called:${c.name}`), ...group.models.map((m) => `model:${m.name}`), ...group.units.map((u) => `unit:${u.id}`),
];

export function openedBy(params: Pick<URLSearchParams, "get">, board: Board): Opened | null {
  const item = params.get("open"), group = params.get("in");
  if (!item) return null;
  const groups = [...board.groups, ...board.folded.single, ...board.folded.unlinked.map(alone)];
  if (!item.startsWith("pool:")) {
    const found = groups.find((g) => itemsIn(g).includes(item));
    return found ? { item, group: found.id } : null;
  }
  const exists = board.pools.some((pool) => `pool:${pool.id}` === item) && (!group || groups.some((g) => g.id === group));
  return exists ? { item, group } : null;
}

export function withOpened(params: URLSearchParams, opened: Opened | null): URLSearchParams {
  const next = new URLSearchParams(params.toString());
  next.delete("open");
  next.delete("in");
  if (opened) next.set("open", opened.item);
  if (opened?.group && opened.item.startsWith("pool:")) next.set("in", opened.group);
  return next;
}

// ─── The cells and lines of a group ─────────────────────────

/** `a` and `b` are what is on a path at its ends: more than one where cells are folded, or where it ends at a stack. */
export type Line = { from: string; to: string; a: string[]; b: string[] };
export type Stack = { key: string; called: string; kind: "all" | "text" | "media"; steps: (Step & { key: string })[] };
export type Unfolded = { called?: boolean; models?: boolean; units?: boolean };
type Column = "called" | "models" | "units";

/** An open cell, and one that is searched for, are shown. */
export function unfoldedFor(group: Group, item: string | null, term: string): Required<Unfolded> {
  const wanted = term.trim().toLowerCase();
  const some = (names: string[], kind: string, called = (name: string) => name) =>
    names.some((name) => `${kind}:${name}` === item || (!!wanted && called(name).toLowerCase().includes(wanted)));
  const { folded, units } = group;
  return {
    called: some(folded.called, "called"), models: some(folded.models, "model"),
    units: some(folded.units, "unit", (id) => units.find((unit) => unit.id === id)?.name ?? ""),
  };
}

/** The rows of a rule, each with the key of its cell. A model has one in every rule that it is in. */
const rowsOf = (called: Called) => ([["text", called.text], ["media", called.media]] as const).map(([kind, steps]) =>
  ({ kind, steps: steps?.map((step, at) => ({ ...step, key: `step:${called.name}:${kind}:${at}` })) }));

/** Where an alias of a model leads to: the row in the rule of the model's own name, or else in the first one. */
function rowFor(group: Group, name: string): string | undefined {
  const rows = group.called.flatMap((c) => rowsOf(c).flatMap(({ steps }) => (steps ?? []).map((step) => ({ ...step, own: c.name === name }))))
    .filter((step) => step.model === name);
  return (rows.find((step) => step.own) ?? rows[0])?.key;
}

export function flowOf(group: Group, unfolded: Unfolded) {
  const split = <T,>(kind: Column, items: T[], idOf: (item: T) => string) => {
    const folded = unfolded[kind] ? [] : group.folded[kind];
    return { shown: items.filter((item) => !folded.includes(idOf(item))), more: items.filter((item) => folded.includes(idOf(item))) };
  };
  const called = split("called", group.called, (c) => c.name);
  const models = split("models", group.models, (m) => m.name);
  const units = split("units", group.units, (u) => u.id);

  const stacks: Stack[] = called.shown.flatMap((c) => rowsOf(c).flatMap(({ kind, steps }) =>
    steps ? [{ key: `stack:${c.name}:${kind}`, called: c.name, kind: c.media ? kind : "all", steps }] : []));

  const lines = new Map<string, Line>();
  const draw = (from: string, to: string, a: string, ...b: string[]) => {
    const line = lines.get(`${from}\n${to}`) ?? { from, to, a: [], b: [] };
    line.a = [...new Set([...line.a, a])];
    line.b = [...new Set([...line.b, ...b])];
    lines.set(`${from}\n${to}`, line);
  };

  // A model has a cell in every stack that it is in. Without one it has a cell of its own.
  const cells: Record<string, string[]> = {};
  for (const step of stacks.flatMap((stack) => stack.steps)) (cells[step.model] ??= []).push(step.key);
  const single = models.shown.filter((m) => !cells[m.name]);
  for (const m of single) cells[m.name] = [`model:${m.name}`];
  for (const m of models.more) cells[m.name] ??= ["more:models"];

  const gone = new Set<string>();
  for (const c of group.called) {
    const from = called.more.includes(c) ? "more:called" : `called:${c.name}`;
    for (const stack of stacks.filter((s) => s.called === c.name))
      draw(from, stack.key, `called:${c.name}`, ...stack.steps.map((step) => step.key));
    if (c.to && !cells[c.to]) {
      gone.add(c.to);
      cells[c.to] = [`gone:${c.to}`];
    }
    if (c.to) draw(from, rowFor(group, c.to) ?? cells[c.to][0], `called:${c.name}`, rowFor(group, c.to) ?? `model:${c.to}`);
  }
  for (const m of group.models) for (const from of cells[m.name]) for (const id of m.units)
    draw(from, units.more.some((u) => u.id === id) ? "more:units" : `unit:${id}`, from.startsWith("step:") ? from : `model:${m.name}`, `unit:${id}`);
  for (const u of group.units) for (const pool of Object.keys(u.gpus))
    draw(units.more.includes(u) ? "more:units" : `unit:${u.id}`, `pool:${pool}`, `unit:${u.id}`, `pool:${pool}`);

  return {
    called: called.shown, stacks, models: single, gone: [...gone], units: units.shown,
    more: { called: called.more, models: models.more, units: units.more }, lines: [...lines.values()],
  };
}

/**
 * What leads to an item and what it leads to, with the item itself. Of a model that is in several rules, only the rows
 * ("step:…") that the path passes.
 */
export function pathOf(group: Group, item: string): Set<string> {
  const next: Record<string, string[]> = {}, before: Record<string, string[]> = {};
  const join = (a: string, b: string) => {
    (next[a] ??= []).push(b);
    (before[b] ??= []).push(a);
  };
  for (const c of group.called) for (const name of [c.to, ...[...(c.text ?? []), ...(c.media ?? [])].map((step) => step.model)])
    if (name) join(`called:${c.name}`, `model:${name}`);
  for (const m of group.models) for (const id of m.units) join(`model:${m.name}`, `unit:${id}`);
  for (const u of group.units) for (const pool of Object.keys(u.gpus)) join(`unit:${u.id}`, `pool:${pool}`);
  const found = new Set([item]);
  const walk = (from: string, along: Record<string, string[]>) => {
    for (const to of along[from] ?? []) {
      found.add(to);
      walk(to, along); // called, model, deployment, GPU: it cannot go round
    }
  };
  walk(item, next);
  walk(item, before);
  for (const c of group.called.filter(({ name }) => found.has(`called:${name}`))) {
    for (const step of rowsOf(c).flatMap(({ steps }) => steps ?? [])) if (found.has(`model:${step.model}`)) found.add(step.key);
    const row = c.to && found.has(`model:${c.to}`) && rowFor(group, c.to);
    if (row) found.add(row);
  }
  return found;
}

export const isOn = (path: Set<string>, line: Line) => line.a.some((of) => path.has(of)) && line.b.some((of) => path.has(of));

// ─── The map of the GPUs ────────────────────────────────────

const MOST_TILES = 12;
const SMALLEST = 0.04; // of the map. In less a name cannot be read, so nothing gets a smaller place.

/** Who holds the GPUs of a pool. "more" are the small ones, "others" what is no model. */
export type Tile = { key: string; gpus: number; size: number; unit?: Unit; units?: Unit[] };

export function tilesOf(board: Board, pool: Pool): Tile[] {
  const holding = (units: Unit[]) =>
    units.filter((unit) => unit.gpus[pool.id]).sort((a, b) => b.gpus[pool.id] - a.gpus[pool.id] || a.name.localeCompare(b.name));
  const many = (key: string, units: Unit[]) => ({ key, units, gpus: units.reduce((all, unit) => all + unit.gpus[pool.id], 0) });
  const models = holding(ofModels(board)), others = holding(board.folded.others);
  const all = pool.used + (pool.free ?? 0) + (pool.unusable ?? 0);
  const large = models.filter((unit, at) => at < MOST_TILES && unit.gpus[pool.id] >= all * SMALLEST);
  const small = models.slice(large.length);
  const shown = small.length > 1 ? large : models;
  return [
    ...shown.map((unit) => ({ key: unit.id, gpus: unit.gpus[pool.id], unit })),
    ...(small.length > 1 ? [many("more", small)] : []),
    many("others", others),
    { key: "unusable", gpus: pool.unusable ?? 0 },
    { key: "free", gpus: pool.free ?? 0 },
  ].filter((tile) => tile.gpus > 0).map((tile) => ({ ...tile, size: Math.max(tile.gpus, all * SMALLEST) }));
}

/** Places on a map that is `ratio` times as wide as high, in percent. The order is kept, so what is free is always last. */
export function areas<T extends { size: number }>(tiles: T[], ratio: number): (T & { x: number; y: number; w: number; h: number })[] {
  const place = (of: T[], x: number, y: number, w: number, h: number): ReturnType<typeof areas<T>> => {
    if (of.length < 2) return of.map((tile) => ({ ...tile, x, y, w, h }));
    const all = of.reduce((total, tile) => total + tile.size, 0);
    let at = 1, first = of[0].size;
    while (at < of.length - 1 && Math.abs(first + of[at].size - all / 2) < Math.abs(first - all / 2)) first += of[at++].size;
    const part = first / all;
    return w * ratio >= h
      ? [...place(of.slice(0, at), x, y, w * part, h), ...place(of.slice(at), x + w * part, y, w * (1 - part), h)]
      : [...place(of.slice(0, at), x, y, w, h * part), ...place(of.slice(at), x, y + h * part, w, h * (1 - part))];
  };
  return place(tiles, 0, 0, 100, 100);
}

/** The deployments with pods that wait for a place in this pool. One that names no type of GPU may wait for any. */
export function waitingFor(board: Board, pool: Pool): { unit: Unit; pods: number }[] {
  const any = `${pool.cluster_id}||${pool.resource}`;
  return ofModels(board)
    .map((unit) => ({ unit, pods: (unit.waiting[pool.id] ?? 0) + (any === pool.id ? 0 : (unit.waiting[any] ?? 0)) }))
    .filter(({ pods }) => pods > 0)
    .sort((a, b) => b.pods - a.pods);
}
