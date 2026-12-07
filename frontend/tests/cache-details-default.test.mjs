import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

async function moduleUrl(path, imports = {}) {
  const source = await readFile(new URL(path, import.meta.url), "utf8");
  let js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
  for (const [name, url] of Object.entries(imports)) js = js.replace(JSON.stringify(name), JSON.stringify(url));
  return `data:text/javascript;base64,${Buffer.from(js).toString("base64")}`;
}

const engines = await moduleUrl("../src/lib/serving-engines.ts");
const {
  DEFAULT_ENGINE_ARGS, DEFAULT_EXTRA_ARGS, ENGINE_ARG_FIELDS, configuredEngineFlags, extraArgsAfterEngineSwitch,
} = await import(engines);
const { normalizeDraft } = await import(await moduleUrl("../src/lib/recipe-drafts.ts", { "@/lib/serving-engines": engines }));
const { roleLaunchArgs } = await import(await moduleUrl("../src/lib/pd-serving.ts", { "@/lib/serving-engines": engines }));

/** The switch that puts the cached-token count in usage.prompt_tokens_details. */
const SWITCH = { vllm: "enable-prompt-tokens-details", sglang: "enable-cache-report" };
const count = (flags, flag) => flags.filter((f) => f === flag).length;

for (const engine of ["vllm", "sglang"]) {
  const key = SWITCH[engine];
  const flag = `--${key}`;

  test(`${engine}: cached-token details are on for a new recipe and for an older one`, () => {
    for (const args of [DEFAULT_ENGINE_ARGS[engine], null]) {
      assert.equal(count(configuredEngineFlags(engine, args, null), flag), 1);
    }
  });

  test(`${engine}: a new recipe carries the switch as a checkbox, not as a free-text line`, () => {
    assert.deepEqual(ENGINE_ARG_FIELDS[engine].find((f) => f.key === key), { key, type: "bool", defaultOn: true });
    assert.equal(DEFAULT_ENGINE_ARGS[engine][key], true);
    assert.equal(DEFAULT_EXTRA_ARGS[engine].includes(flag), false);
  });

  test(`${engine}: editing a stored recipe keeps the opt-out`, () => {
    const { input, relocated } = normalizeDraft({ engine, engine_args: { [key]: false } });
    assert.equal(input.engine_args[key], false);
    assert.deepEqual(relocated, []);
    assert.equal(count(configuredEngineFlags(engine, input.engine_args, input.vllm_extra_args), flag), 0);
  });

  test(`${engine}: a switch typed in the free-text args stays where it is and shows once`, () => {
    for (const structured of [null, { [key]: true }, { [key]: false }]) {
      const flags = configuredEngineFlags(engine, structured, ["--log-level=info", flag]);
      assert.equal(count(flags, flag), 1);
      assert.equal(flags.at(-1), flag);
    }
  });
}

test("a prefill/decode pool launches with cached-token details unless the recipe or the pool turns it off", () => {
  const flag = `--${SWITCH.vllm}`;
  const dep = { model_path: "/models/m", engine_args: null, vllm_extra_args: null, runtime: null, pd_config: { prefill: {}, decode: {} } };
  for (const role of ["prefill", "decode"]) assert.equal(count(roleLaunchArgs(dep, role), flag), 1);

  const off = { ...dep, engine_args: { [SWITCH.vllm]: false } };
  for (const role of ["prefill", "decode"]) assert.equal(count(roleLaunchArgs(off, role), flag), 0);

  const one = { ...dep, pd_config: { prefill: {}, decode: { engine_args: { [SWITCH.vllm]: false } } } };
  assert.deepEqual(["prefill", "decode"].map((role) => count(roleLaunchArgs(one, role), flag)), [1, 0]);

  const typed = { ...dep, vllm_extra_args: [flag] };
  for (const role of ["prefill", "decode"]) assert.equal(count(roleLaunchArgs(typed, role), flag), 1);
});

test("switching engine drops the old engine's default switches from the free-text args", () => {
  assert.deepEqual(
    extraArgsAfterEngineSwitch("vllm", "sglang", ["--host=0.0.0.0", "--kv-cache-metrics", "--enable-prompt-tokens-details", "--log-level=info"]),
    ["--log-level=info"],
  );
  assert.deepEqual(
    extraArgsAfterEngineSwitch("sglang", "vllm", ["--enable-cache-report", "--enable-metrics", "--log-level=info"]),
    ["--log-level=info", "--host=0.0.0.0", "--kv-cache-metrics"],
  );
});
