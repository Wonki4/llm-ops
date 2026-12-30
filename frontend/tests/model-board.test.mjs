import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/model-board.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const { areas, busy, everyUnit, flowOf, isOn, narrowed, openedBy, pathOf, problemsBy, tilesOf, unfoldedFor, waitingFor, withOpened } =
  await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);

const H200 = "a|H200|nvidia.com/gpu", A100 = "b|A100|nvidia.com/gpu";
const NONE = { called: [], models: [], units: [] };
const called = (name, more) => ({ name, to: null, text: null, media: null, fallbacks: [], ...more });
const model = (name, ...units) => ({ name, listed: true, units, providers: [], unknown: 0, addresses: [], dead: false, same_address: 1, fallbacks: [] });
const unit = (name, gpus, more) => ({ id: `a/ns/${name}`, name, cluster_id: "a", cluster: "A", ns: "ns", gpus, waiting: {}, per_pod: 8, troubles: [], roles: [], ...more });
const group = (id, calls, models, units, folded = NONE) => ({ id, called: calls, models, units, gpus: Object.assign({}, ...units.map((u) => u.gpus)), folded });

const GLM = group("glm",
  [called("glm", { text: [{ up_to: 24000, model: "glm" }, { up_to: null, model: "glm-long" }], media: [{ up_to: null, model: "vision" }] }), called("chat", { to: "glm" })],
  [model("glm", "a/ns/prod"), model("glm-long", "a/ns/long"), model("vision", "a/ns/vision"), model("other", "a/ns/prod")],
  [unit("prod", { [H200]: 48 }), unit("long", { [H200]: 56 }), unit("vision", { [A100]: 8 }, { cluster_id: "b", cluster: "B" })]);

const ends = (flow) => flow.lines.map((line) => `${line.from} > ${line.to}`).sort();

test("a model in a rule is drawn in its stack, and every other one alone", () => {
  const flow = flowOf(GLM, {});
  assert.deepEqual(flow.stacks.map((s) => [s.key, s.kind, s.steps.map((step) => step.key)]), [
    ["stack:glm:text", "text", ["step:glm:text:0", "step:glm:text:1"]], ["stack:glm:media", "media", ["step:glm:media:0"]],
  ]);
  assert.deepEqual(flow.models.map((m) => m.name), ["other"]);
  assert.deepEqual(ends(flow), [
    "called:chat > step:glm:text:0", "called:glm > stack:glm:media", "called:glm > stack:glm:text",
    "model:other > unit:a/ns/prod", "step:glm:media:0 > unit:a/ns/vision",
    "step:glm:text:0 > unit:a/ns/prod", "step:glm:text:1 > unit:a/ns/long",
    `unit:a/ns/long > pool:${H200}`, `unit:a/ns/prod > pool:${H200}`, `unit:a/ns/vision > pool:${A100}`,
  ].sort());
});

test("a rule without rows for images has one stack for all requests", () => {
  const flow = flowOf(group("x", [called("x", { text: [{ up_to: 5, model: "x" }, { up_to: null, model: "y" }] })], [model("x"), model("y")], []), {});
  assert.deepEqual(flow.stacks.map((s) => s.kind), ["all"]);
});

test("a name that leads to a model that is not there still has a cell to point at", () => {
  const flow = flowOf(group("old", [called("old", { to: "gone" })], [], []), {});
  assert.deepEqual([flow.gone, ends(flow)], [["gone"], ["called:old > gone:gone"]]);
});

test("what is folded is one cell with the lines of all that is in it", () => {
  const units = [1, 2, 3].map((n) => unit(`d${n}`, { [H200]: n }));
  const folded = group("m", [called("c", { to: "m" })], [model("m", ...units.map((u) => u.id)), model("n", units[1].id)], units,
    { called: [], models: [], units: [units[1].id, units[2].id] });
  const flow = flowOf(folded, {});
  assert.deepEqual([flow.units.map((u) => u.name), flow.more.units.map((u) => u.name)], [["d1"], ["d2", "d3"]]);
  assert.deepEqual(ends(flow), [
    "called:c > model:m", "model:m > more:units", "model:m > unit:a/ns/d1", "model:n > more:units", `more:units > pool:${H200}`, `unit:a/ns/d1 > pool:${H200}`,
  ]);
  assert.deepEqual(flow.lines.find((line) => line.from === "more:units").a, units.slice(1).map((u) => `unit:${u.id}`));
  assert.equal(flowOf(folded, { units: true }).more.units.length, 0);
});

test("names with a colon in them keep to their own stacks", () => {
  const steps = [{ up_to: 5, model: "x" }, { up_to: null, model: "y" }];
  const flow = flowOf(group("g", [called("a", { text: steps }), called("a:b", { text: steps })], [model("x"), model("y")], []), {});
  assert.deepEqual(ends(flow), ["called:a > stack:a:text", "called:a:b > stack:a:b:text"]);
});

test("a cell that is open or searched for is not left in a fold", () => {
  const g = group("m", [], [model("m"), model("lora-1"), model("lora-2")], [unit("d1", {}), unit("d2", {})],
    { called: [], models: ["lora-1", "lora-2"], units: ["a/ns/d1", "a/ns/d2"] });
  assert.deepEqual(unfoldedFor(g, null, ""), { called: false, models: false, units: false });
  assert.deepEqual(unfoldedFor(g, "unit:a/ns/d2", " LORA-2"), { called: false, models: true, units: true });
  assert.deepEqual(unfoldedFor(g, "model:m", "m"), { called: false, models: false, units: false });
});

test("the path of a cell is what leads to it and what it leads to", () => {
  const path = (item) => [...pathOf(GLM, item)].filter((of) => !of.startsWith("step:")).sort();
  assert.deepEqual(path("model:glm-long"), ["called:glm", "model:glm-long", `pool:${H200}`, "unit:a/ns/long"]);
  assert.deepEqual(path("unit:a/ns/prod"), ["called:chat", "called:glm", "model:glm", "model:other", `pool:${H200}`, "unit:a/ns/prod"]);
  assert.deepEqual(path(`pool:${A100}`), ["called:glm", "model:vision", `pool:${A100}`, "unit:a/ns/vision"]);
  assert.deepEqual(path("called:chat"), ["called:chat", "model:glm", `pool:${H200}`, "unit:a/ns/prod"]);
});

test("only the cells and lines that a request passes are on the path of a name", () => {
  const rule = (...names) => names.map((name, at) => ({ up_to: at < names.length - 1 ? 1000 * (at + 1) : null, model: name }));
  const shared = group("glm",
    [called("glm", { text: rule("qwen", "glm", "long") }), called("chat", { to: "qwen" }), called("qwen", { text: rule("qwen", "long") }), called("best", { to: "glm" })],
    [model("glm", "a/ns/prod"), model("long", "a/ns/long"), model("qwen", "a/ns/qwen")],
    [unit("prod", { [H200]: 48 }), unit("long", { [H200]: 56 }), unit("qwen", { [A100]: 8 })]);
  const flow = flowOf(shared, {});
  const on = (item) => {
    const path = pathOf(shared, item);
    return [...flow.stacks.flatMap((s) => s.steps).map((s) => s.key).filter((key) => path.has(key)),
      ...flow.lines.filter((line) => isOn(path, line)).map((line) => `${line.from} > ${line.to}`)].sort();
  };
  const long = "unit:a/ns/long", qwen = "unit:a/ns/qwen", prod = "unit:a/ns/prod";
  const gpus = [`${long} > pool:${H200}`, `${qwen} > pool:${A100}`];
  assert.deepEqual(on("called:qwen"), ["called:qwen > stack:qwen:text", "step:qwen:text:0", `step:qwen:text:0 > ${qwen}`,
    "step:qwen:text:1", `step:qwen:text:1 > ${long}`, ...gpus].sort());
  // An alias leads to the model in the rule of its own name.
  assert.deepEqual(on("called:chat"), ["called:chat > step:qwen:text:0", "step:qwen:text:0", `step:qwen:text:0 > ${qwen}`, gpus[1]].sort());
  assert.deepEqual(on("called:best"), ["called:best > step:glm:text:1", "step:glm:text:1", `step:glm:text:1 > ${prod}`, `${prod} > pool:${H200}`].sort());
  // Every rule that a model is in leads to it.
  assert.deepEqual(on("model:long"), ["called:glm > stack:glm:text", "called:qwen > stack:qwen:text", "step:glm:text:2", `step:glm:text:2 > ${long}`,
    "step:qwen:text:1", `step:qwen:text:1 > ${long}`, gpus[0]].sort());
});

const single = group("embed", [], [model("embed", "a/ns/embed")], [unit("embed", { [H200]: 1 })]);
const BOARD = {
  clusters: [{ id: "a", name: "A" }, { id: "b", name: "B" }],
  pools: [{ id: H200, cluster_id: "a", cluster: "A", type: "H200", resource: "nvidia.com/gpu", total: 128, used: 114, free: 12, most_free: 4, unusable: 2 },
    { id: A100, cluster_id: "b", cluster: "B", type: "A100", resource: "nvidia.com/gpu", total: 64, used: 8, free: 56, most_free: 8, unusable: 0 }],
  problems: [{ kind: "waiting", item: "unit:a/ns/long", group: "glm", count: 1 }, { kind: "missing_model", item: null, group: null, target: "x" }],
  groups: [GLM],
  folded: {
    single: [single], cloud: [{ provider: "OpenAI", models: ["gpt", "gpt-mini"] }], unknown: [{ name: "far", addresses: ["http://far"] }],
    unlinked: [unit("bench", { [H200]: 4 })], others: [unit("notebook", { [H200]: 5 })],
  },
};

test("a search keeps whole groups", () => {
  const found = narrowed(BOARD, " LONG ", "");
  assert.deepEqual(found.groups, [GLM]);
  assert.deepEqual([found.folded.single, found.folded.cloud, found.folded.unlinked, found.folded.others], [[], [], [], []]);
  assert.deepEqual(narrowed(BOARD, "mini", "").folded.cloud, [{ provider: "OpenAI", models: ["gpt-mini"] }]);
  assert.deepEqual(narrowed(BOARD, "openai", "").folded.cloud, BOARD.folded.cloud);
  assert.deepEqual(narrowed(BOARD, "embed", "").problems, []);
  assert.equal(narrowed(BOARD, "", ""), BOARD);
});

test("a cluster keeps what runs in it", () => {
  const found = narrowed(BOARD, "", "b");
  assert.deepEqual([found.pools.map((p) => p.id), found.groups.length, found.problems.length], [[A100], 1, 1]);
  assert.deepEqual(Object.values(found.folded).map((of) => of.length), [0, 0, 0, 0, 0]);
  assert.equal(narrowed(BOARD, "", "gone"), BOARD);
});

test("the address keeps what is open and gives it back", () => {
  const params = withOpened(new URLSearchParams("cluster=a"), { item: `pool:${H200}`, group: "glm" });
  assert.equal(params.get("cluster"), "a");
  assert.deepEqual(openedBy(new URLSearchParams(params.toString()), BOARD), { item: `pool:${H200}`, group: "glm" });
  assert.deepEqual(openedBy(new URLSearchParams("open=unit:a/ns/long"), BOARD), { item: "unit:a/ns/long", group: "glm" });
  assert.deepEqual(openedBy(new URLSearchParams("open=model:embed"), BOARD), { item: "model:embed", group: "embed" });
  assert.deepEqual(openedBy(new URLSearchParams("open=unit:a/ns/bench"), BOARD), { item: "unit:a/ns/bench", group: "a/ns/bench" });
  assert.deepEqual(openedBy(new URLSearchParams(`open=pool:${H200}`), BOARD), { item: `pool:${H200}`, group: null });
  assert.equal(openedBy(new URLSearchParams("open=model:gone"), BOARD), null);
  assert.equal(openedBy(new URLSearchParams(`open=pool:${H200}&in=gone`), BOARD), null);
  assert.equal(withOpened(params, null).toString(), "cluster=a");
});

test("the map says who holds the GPUs, and adds up to all of them", () => {
  const tiles = tilesOf(BOARD, BOARD.pools[0]);
  assert.deepEqual(tiles.map((tile) => [tile.key, tile.gpus]), [
    ["a/ns/long", 56], ["a/ns/prod", 48], ["more", 5], ["others", 5], ["unusable", 2], ["free", 12],
  ]);
  assert.equal(tiles.reduce((sum, tile) => sum + tile.gpus, 0), 128);
  assert.deepEqual(tiles[2].units.map((u) => u.name), ["bench", "embed"]);
  assert.deepEqual(tiles[3].units.map((u) => u.name), ["notebook"]);
});

test("a single small one has its own place, and a pool that is only partly seen has no free ones", () => {
  const few = { ...BOARD, folded: { ...BOARD.folded, unlinked: [], others: [] } };
  const tiles = tilesOf(few, { ...BOARD.pools[0], used: 105, free: null, unusable: null });
  assert.deepEqual(tiles.map((tile) => [tile.key, tile.gpus, tile.size]), [["a/ns/long", 56, 56], ["a/ns/prod", 48, 48], ["a/ns/embed", 1, 4.2]]);
});

test("the places fill the map and are as large as what they hold", () => {
  const tiles = [40, 30, 20, 7, 3].map((size, key) => ({ key, size }));
  const placed = areas(tiles, 3);
  for (const { size, w, h, x, y } of placed) {
    assert.ok(Math.abs(w * h / 100 - size) < 1e-9);
    assert.ok(x >= 0 && y >= 0 && x + w < 100.001 && y + h < 100.001);
  }
  for (const [i, a] of placed.entries()) for (const b of placed.slice(i + 1)) {
    const apart = a.x + a.w <= b.x + 1e-9 || b.x + b.w <= a.x + 1e-9 || a.y + a.h <= b.y + 1e-9 || b.y + b.h <= a.y + 1e-9;
    assert.ok(apart, `${a.key} and ${b.key}`);
  }
  assert.deepEqual(areas([], 3), []);
});

test("pods that wait are found by the type they ask for, or by none", () => {
  const waits = { ...BOARD, groups: [group("w", [], [], [
    unit("one", {}, { waiting: { [H200]: 2 } }), unit("any", {}, { waiting: { "a||nvidia.com/gpu": 1 } }), unit("far", {}, { waiting: { [A100]: 1 } }),
  ])] };
  assert.deepEqual(waitingFor(waits, BOARD.pools[0]).map(({ unit: u, pods }) => [u.name, pods]), [["one", 2], ["any", 1]]);
});

test("problems are found by the cell they belong to", () => {
  assert.deepEqual(problemsBy(BOARD.problems)["unit:a/ns/long"].map((p) => p.kind), ["waiting"]);
});

const used = (pools, more) => ({ usage: { now: {}, parts: [], pools }, ...more });
const at = (now, known, high = now) => ({ now, known, high });

test("how busy GPUs are is weighed by their number, and what is not known is left out", () => {
  const units = [
    unit("a", { [H200]: 30 }, used({ [H200]: at(0.9, 30) })), unit("b", { [H200]: 10, [A100]: 2 }, used({ [H200]: at(0.1, 10) })),
    unit("c", { [H200]: 5 }), unit("d", { [H200]: 5 }, { usage: null }), unit("e", { [H200]: 4 }, used({ [H200]: at(null, 0, 1) })),
  ];
  const found = busy(units, H200);
  assert.deepEqual([Math.round(found.util * 1000), found.known, found.held], [700, 40, 54]);
  assert.deepEqual(busy(units, A100), { util: null, known: 0, held: 2 });
});

test("the bar of a pool says the same as the tiles of its map", () => {
  const give = (now) => (of) => ({ ...of, ...used({ [H200]: at(now, of.gpus[H200] ?? 0) }) });
  const with_ = (g, now) => ({ ...g, units: g.units.map(give(now)) });
  const { folded } = BOARD;
  const board = { ...BOARD, groups: BOARD.groups.map((g) => with_(g, 0.8)), folded: {
    ...folded, single: folded.single.map((g) => with_(g, 0.2)), unlinked: folded.unlinked.map(give(0)), others: folded.others.map(give(0.5)) } };
  const tiles = tilesOf(board, board.pools[0]).map((tile) => busy(tile.units ?? (tile.unit ? [tile.unit] : []), H200)).filter((of) => of.known);
  const bar = busy(everyUnit(board), H200);
  assert.equal(bar.known, board.pools[0].used);
  assert.ok(Math.abs(bar.util - tiles.reduce((all, of) => all + of.util * of.known, 0) / bar.known) < 1e-9);
});

test("a search and a cluster narrow what was hardly used", () => {
  const line = (id, group, name, pool) => ({ unit: id, group, name, ns: "ns", pool, gpus: 8, util: 0, rpm: 0, note: null });
  const board = { ...BOARD, idle: [
    line("a/ns/long", "glm", "long", H200), line("a/ns/vision", "glm", "vision", A100), line("a/ns/notebook", null, "notebook", H200), line("a/ns/embed", "embed", "embed", H200),
  ] };
  const names = (...by) => narrowed(board, ...by).idle.map((one) => one.name);
  assert.deepEqual(names("", "b"), ["vision"]);
  assert.deepEqual(names("chat", ""), ["long", "vision"]);
  assert.deepEqual(names("noteb", ""), ["notebook"]);
  assert.deepEqual(names("", ""), ["long", "vision", "notebook", "embed"]);
});

test("a board from before this was known has none of it", () => {
  assert.equal(narrowed(BOARD, "glm", "").idle, undefined);
  assert.deepEqual(busy(everyUnit(BOARD), H200), { util: null, known: 0, held: 114 });
});
