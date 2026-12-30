import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/lib/model-board.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext } });
const {
  apart, areas, busy, busyOn, everyUnit, flowOf, groupName, isOn, matching, namesFor, narrowed, openedBy, outOfFold, pathOf, problemsBy, tilesOf, troublesOf,
  uncounted, waitingFor, withOpened,
} =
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
    "called:chat > step:glm:text:0", "called:glm > step:glm:media:0", "called:glm > step:glm:text:0", "called:glm > step:glm:text:1",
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

test("what is looked at comes out of its fold, and one that is left behind comes with it", () => {
  const units = [1, 2, 3, 4].map((n) => unit(`d${n}`, { [H200]: n }));
  const folded = group("m", [], units.map((u, n) => model(`m${n + 1}`, u.id)), units, { called: [], models: [], units: units.slice(1).map((u) => u.id) });
  const cells = (...items) => { const { units: shown, more } = flowOf(folded, {}, outOfFold(folded, items)); return [shown.map((u) => u.name), more.units.map((u) => u.name)]; };
  assert.deepEqual(cells(), [["d1"], ["d2", "d3", "d4"]]);
  assert.deepEqual(cells("model:m3"), [["d1", "d3"], ["d2", "d4"]]);
  assert.deepEqual(cells("model:m3", "model:m2"), [["d1", "d2", "d3", "d4"], []]);
});

test("more than a look can take in stays folded, but for what is looked at itself", () => {
  const units = Array.from({ length: 30 }, (_, n) => unit(`d${n}`, { [H200]: 1 }));
  const many = group("m", [], [model("m", ...units.map((u) => u.id))], units, { called: [], models: [], units: units.slice(5).map((u) => u.id) });
  assert.deepEqual([...outOfFold(many, ["model:m"])], ["model:m"]);
  assert.deepEqual([...outOfFold(many, [`pool:${H200}`])].filter((of) => of.startsWith("unit:")), []);
  assert.equal(flowOf(many, {}, outOfFold(many, [`unit:${units[20].id}`])).units.length, 6);
  const out = (count) => outOfFold(group("m", [], [model("m", ...units.slice(0, count).map((u) => u.id))], units,
    { called: [], models: [], units: units.map((u) => u.id) }), ["model:m"]).size - 1;
  assert.deepEqual([out(12), out(13)], [12, 0]);
});

test("one of several with the same name is told by its cluster, and by its namespace where that is not enough", () => {
  const glm = (id, cluster, ns = "ns") => unit("glm", {}, { id, cluster_id: cluster, cluster: cluster.toUpperCase(), ns });
  const g = group("g", [], [], [glm("1", "a"), glm("2", "a", "test"), glm("3", "b"), unit("other", {})]);
  assert.deepEqual(g.units.map((u) => apart(g, u)), [{ cluster: "A", ns: "ns" }, { cluster: "A", ns: "test" }, { cluster: "B", ns: null }, null]);
});

test("names with a colon in them keep to their own stacks", () => {
  const steps = [{ up_to: 5, model: "x" }, { up_to: null, model: "y" }];
  const flow = flowOf(group("g", [called("a", { text: steps }), called("a:b", { text: steps })], [model("x"), model("y")], []), {});
  assert.deepEqual(ends(flow), ["called:a > step:a:text:0", "called:a > step:a:text:1", "called:a:b > step:a:b:text:0", "called:a:b > step:a:b:text:1"]);
});

test("a cell that is open or searched for is not left in a fold", () => {
  const g = group("m", [], [model("m"), model("lora-1"), model("lora-2")], [unit("d1", {}), unit("d2", {})],
    { called: [], models: ["lora-1", "lora-2"], units: ["a/ns/d1", "a/ns/d2"] });
  assert.deepEqual(matching(g, " LORA-2"), ["model:lora-2"]);
  assert.deepEqual(matching(g, "D"), ["unit:a/ns/d1", "unit:a/ns/d2"]);
  assert.deepEqual(matching(g, " "), []);
  assert.deepEqual([...outOfFold(g, ["unit:a/ns/d2", ...matching(g, "lora-1")])].sort(), ["model:lora-1", "unit:a/ns/d2"]);
});

test("the path of a cell is what leads to it and what it leads to", () => {
  const path = (item) => [...pathOf(GLM, item)].filter((of) => !of.startsWith("step:")).sort();
  assert.deepEqual(path("model:glm-long"), ["called:glm", "model:glm-long", `pool:${H200}`, "unit:a/ns/long"]);
  assert.deepEqual(path("unit:a/ns/prod"), ["called:chat", "called:glm", "model:glm", "model:other", `pool:${H200}`, "unit:a/ns/prod"]);
  assert.deepEqual(path(`pool:${A100}`), ["called:glm", "model:vision", `pool:${A100}`, "unit:a/ns/vision"]);
  assert.deepEqual(path("called:chat"), ["called:chat", "model:glm", `pool:${H200}`, "unit:a/ns/prod"]);
  const both = [...pathOf(GLM, "called:chat", "unit:a/ns/vision")].filter((of) => !of.startsWith("step:")).sort();
  assert.deepEqual(both, ["called:chat", "called:glm", "model:glm", "model:vision", `pool:${H200}`, `pool:${A100}`, "unit:a/ns/prod", "unit:a/ns/vision"]);
});

test("the names that reach a deployment are those that lead there, and a model's own unless it leads elsewhere", () => {
  assert.deepEqual(namesFor(GLM, "unit:a/ns/prod"), ["glm", "chat", "other"]);
  assert.deepEqual(namesFor(GLM, "unit:a/ns/long"), ["glm", "glm-long"]);
  assert.deepEqual(namesFor(GLM, "model:vision"), ["glm", "vision"]);
  const away = group("x", [called("x", { to: "y" })], [model("x", "a/ns/x"), model("y", "a/ns/y")], [unit("x", {}), unit("y", {})]);
  assert.deepEqual([namesFor(away, "unit:a/ns/x"), namesFor(away, "unit:a/ns/y")], [[], ["x", "y"]]);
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
  assert.deepEqual(on("called:qwen"), ["called:qwen > step:qwen:text:0", "called:qwen > step:qwen:text:1", "step:qwen:text:0", `step:qwen:text:0 > ${qwen}`,
    "step:qwen:text:1", `step:qwen:text:1 > ${long}`, ...gpus].sort());
  // An alias leads to the model in the rule of its own name.
  assert.deepEqual(on("called:chat"), ["called:chat > step:qwen:text:0", "step:qwen:text:0", `step:qwen:text:0 > ${qwen}`, gpus[1]].sort());
  assert.deepEqual(on("called:best"), ["called:best > step:glm:text:1", "step:glm:text:1", `step:glm:text:1 > ${prod}`, `${prod} > pool:${H200}`].sort());
  // Every rule that a model is in leads to it.
  assert.deepEqual(on("model:long"), ["called:glm > step:glm:text:2", "called:qwen > step:qwen:text:1", "step:glm:text:2", `step:glm:text:2 > ${long}`,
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

test("a search tells only the problems of what it found, and of what that leads to", () => {
  const kinds = (...by) => narrowed(BOARD, ...by).problems.map((p) => p.item);
  assert.deepEqual([kinds("glm-long", ""), kinds("glm", ""), kinds("vision", ""), kinds("chat", ""), kinds("", "")],
    [["unit:a/ns/long"], ["unit:a/ns/long"], [], [], ["unit:a/ns/long", null]]);
});

test("a cluster keeps what runs in it", () => {
  const here = { kind: "crash", item: "unit:a/ns/vision", group: "glm", count: 1 }, model_ = { kind: "no_ready", item: "model:vision", models: ["vision"], group: "glm" };
  const found = narrowed({ ...BOARD, problems: [...BOARD.problems, here, model_] }, "", "b");
  assert.deepEqual([found.pools.map((p) => p.id), found.groups.length, found.problems], [[A100], 1, [here, model_]]);
  assert.deepEqual(Object.values(found.folded).map((of) => of.length), [0, 0, 0, 0, 0]);
  assert.equal(narrowed(BOARD, "", "gone"), BOARD);
});

test("what stops several models is found by each of them, and what is wrong with a rule by all that it leads to", () => {
  const down = group("g", [called("chat", { to: "m2" }), called("m3", { text: [{ up_to: null, model: "m4" }] })],
    [model("m1", "a/ns/x"), model("m2", "a/ns/x"), model("m3", "a/ns/y"), model("m4", "a/ns/y")], [unit("x", {}), unit("y", {}, { cluster_id: "b" })]);
  const board = { ...BOARD, groups: [down], problems: [
    { kind: "no_ready", item: "model:m1", models: ["m1", "m2"], group: "g" }, { kind: "missing_model", via: "rule", item: "called:m3", name: "m3", group: "g" },
  ] };
  const kinds = (...by) => narrowed(board, ...by).problems.map((p) => p.kind);
  assert.deepEqual([kinds("m1", ""), kinds("m2", ""), kinds("chat", ""), kinds("m4", "")], [["no_ready"], ["no_ready"], ["no_ready"], ["missing_model"]]);
  assert.deepEqual([kinds("", "a"), kinds("", "b"), kinds("m2", "a"), kinds("m2", "b"), kinds("m", "b")], [["no_ready"], ["missing_model"], ["no_ready"], [], ["missing_model"]]);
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
  const both = problemsBy([{ kind: "no_ready", item: "model:m1", models: ["m1", "m2"] }]);
  assert.deepEqual(Object.entries(both).map(([item, of]) => [item, of.length]), [["model:m1", 1], ["model:m2", 1]]);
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
  assert.deepEqual([names("chat", ""), names("glm", ""), names("glm-long", "")], [[], ["long", "vision"], ["long"]]);
  assert.deepEqual([names("noteb", ""), names("embed", ""), names("embed", "b"), names("glm", "b")], [["notebook"], ["embed"], [], ["vision"]]);
  const both = narrowed({ ...board, idle: [...board.idle, line("a/ns/long", "glm", "long", A100), line("a/ns/bench", "a/ns/bench", "bench", H200)] }, "", "a").idle;
  assert.deepEqual(both.map((one) => [one.name, one.pool]), [["long", H200], ["notebook", H200], ["embed", H200], ["bench", H200]]);
  assert.deepEqual(names("", ""), ["long", "vision", "notebook", "embed"]);
});

test("clusters whose GPUs were not looked at are named beside the number of those that were hardly used", () => {
  const with_ = (...usage) => uncounted({ ...BOARD, usage }).map((c) => c.name);
  const read = (id, days = 7) => ({ cluster_id: id, state: "read", days });
  const none = { cluster_id: "b", state: "none", days: null };
  assert.deepEqual([with_(read("a"), read("b")), with_(read("a"), none), with_(read("a")), with_(read("a"), read("b", 3))], [[], ["B"], ["B"], ["B"]]);
  // One without GPUs has none to count, and one that is not chosen is not asked for.
  assert.deepEqual(uncounted({ ...BOARD, usage: [read("a")], pools: BOARD.pools.slice(0, 1) }), []);
});

test("on a path only the GPUs of the deployments on it count", () => {
  const give = (now) => (of) => ({ ...of, ...used({ [H200]: at(now, of.gpus[H200] ?? 0) }) });
  const g = { ...GLM, units: [give(0.94)(GLM.units[0]), give(0.5)(GLM.units[1]), GLM.units[2]] };
  assert.deepEqual(busyOn(g, H200, pathOf(g, "called:chat")), { util: 0.94, known: 48, held: 48 });
  assert.equal(busyOn(g, H200, null).held, 104);
  assert.equal(busyOn(g, H200, pathOf(g, `pool:${H200}`)).held, 104);
});

// ─── What to look at ────────────────────────────────────────

const problem = (kind, item, name, more) => ({ kind, item, name, more: 0, count: 1, target: null, via: null, group: "g", clusters: ["A"], ...more });
const ofModels = (kind, names, more) => problem(kind, `model:${names[0]}`, names[0], { more: names.length - 1, models: names, ...more });
const troubles = (g, ...problems) => troublesOf({ ...BOARD, groups: [{ ...g, id: "g" }], problems }).map((row) => [row.name, row.item, row.problems.map((p) => p.kind), row.clusters, row.names]);

test("a model that nobody answers for and the pods that are the cause are one thing to look at", () => {
  const down = group("g", [called("chat", { to: "whisper" })], [model("whisper", "a/ns/w"), model("fine", "a/ns/f")], [unit("w", {}, { cluster: "B" }), unit("f", {})]);
  const [no_ready, crash, slow] = [ofModels("no_ready", ["whisper"], { clusters: ["B"] }), problem("crash", "unit:a/ns/w", "w", { clusters: ["B"] }), problem("slow", "unit:a/ns/f", "f")];
  assert.deepEqual(troubles(down, no_ready, crash, slow), [
    ["whisper", "unit:a/ns/w", ["no_ready", "crash"], ["B"], ["chat", "whisper"]],
    ["f", "unit:a/ns/f", ["slow"], ["A"], ["fine"]],
  ]);
  assert.deepEqual(troubles(down, no_ready), [["whisper", "model:whisper", ["no_ready"], ["B"], ["chat", "whisper"]]]);
});

test("of several deployments behind a dead model none is the one to open", () => {
  const down = group("g", [], [model("m", "a/ns/x", "a/ns/y")], [unit("x", {}), unit("y", {}, { cluster: null })]);
  const [crash, image] = [problem("crash", "unit:a/ns/x", "x"), problem("image", "unit:a/ns/y", "y", { clusters: [null] })];
  assert.deepEqual(troubles(down, ofModels("no_ready", ["m"], { clusters: ["A", null] }), crash, image),
    [["m", "model:m", ["no_ready", "crash", "image"], ["A", null], ["m"]]]);
});

test("a deployment behind two dead models is told once, with the first of them", () => {
  const down = group("g", [], [model("m", "a/ns/x"), model("n", "a/ns/x", "a/ns/y")], [unit("x", {}), unit("y", {})]);
  const rows = troubles(down, ofModels("no_ready", ["m"]), ofModels("no_ready", ["n"]), problem("crash", "unit:a/ns/x", "x"));
  assert.deepEqual(rows.map((row) => row.slice(0, 3)), [["m", "unit:a/ns/x", ["no_ready", "crash"]], ["n", "model:n", ["no_ready"]]]);
});

test("models that fail together are all told", () => {
  const down = group("g", [called("chat", { to: "m2" })], [model("m1", "a/ns/x"), model("m2", "a/ns/x"), model("m3", "a/ns/x", "a/ns/y")],
    [unit("x", {}), unit("y", {})]);
  assert.deepEqual(troubles(down, ofModels("no_ready", ["m1", "m2"]))[0][4], ["chat", "m1", "m2"]);
  assert.deepEqual(troubles(down, ofModels("no_router", ["m1", "m2"], { target: "r", clusters: ["B"] }))[0].slice(3), [["B"], ["chat", "m1", "m2"]]);
});

test("two troubles of one deployment are one thing to look at, and of a wrong rule only its name suffers", () => {
  const missing = (via, item, name) => problem("missing_model", item, name, { via, target: "x", clusters: [] });
  const g = { ...GLM, id: "g" };
  assert.deepEqual(troubles(g, missing("rule", "model:glm", "glm"), problem("queue", "unit:a/ns/long", "long"), problem("waiting", "unit:a/ns/long", "long"), problem("no_name", "unit:a/ns/vision", "vision", { clusters: ["B"] })), [
    ["glm", "model:glm", ["missing_model"], [], ["glm"]],
    ["long", "unit:a/ns/long", ["queue", "waiting"], ["A"], ["glm", "glm-long"]],
    ["vision", "unit:a/ns/vision", ["no_name"], ["B"], []],
  ]);
  const of = (...by) => troubles(g, missing(...by))[0][4];
  assert.deepEqual([of("rule", "called:glm", "glm"), of("alias", "called:chat", "chat"), of("fallback", "called:chat", "chat"), of("fallback", "model:glm", "glm")],
    [["glm"], ["chat"], ["chat"], ["glm", "chat"]]);
  assert.deepEqual(troubles(group("m", [called("chat", { to: "m" })], [model("m", "a/ns/x")], [unit("x", {})]), missing("fallback", "called:chat", "chat"))[0][4], ["chat"]);
  assert.deepEqual(troublesOf({ ...BOARD, problems: [missing("fallback", null, null), missing("fallback", null, null)] }).map((row) => [row.item, row.names]), [[null, []], [null, []]]);
  const one = troublesOf({ ...BOARD, clusters: BOARD.clusters.slice(0, 1), groups: [g], problems: [problem("queue", "unit:a/ns/long", "long")] });
  assert.deepEqual(one[0].clusters, []); // there is no other one
});

test("a row keeps its key when others come before it", () => {
  const [a, b] = [problem("queue", "unit:a/ns/prod", "prod"), problem("queue", "unit:a/ns/long", "long")];
  const keys = (...problems) => troublesOf({ ...BOARD, groups: [{ ...GLM, id: "g" }], problems }).map((row) => row.key);
  assert.deepEqual(keys(a, b), keys(b, a).reverse());
});

test("a group is called by a name that people know", () => {
  assert.deepEqual([groupName(GLM), groupName(single), groupName(group("a/ns/x", [], [], [unit("x", {})]))], ["glm", "embed", "x"]);
});

test("a board from before this was known has none of it", () => {
  assert.equal(narrowed(BOARD, "glm", "").idle, undefined);
  assert.deepEqual(busy(everyUnit(BOARD), H200), { util: null, known: 0, held: 114 });
});
