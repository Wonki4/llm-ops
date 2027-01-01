import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";
import { tileFor } from "../scripts/update-hub-logos.mjs";

const root = new URL("../", import.meta.url);

async function moduleUrl(path, imports = {}) {
  const source = await readFile(new URL(path, root), "utf8");
  let js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
  for (const [name, url] of Object.entries(imports)) js = js.replace(JSON.stringify(name), JSON.stringify(url));
  return `data:text/javascript;base64,${Buffer.from(js).toString("base64")}`;
}

const owners = await moduleUrl("src/lib/hub-avatar-owners.ts");
const { hubAvatarOwners, hubLogo } = await import(owners);
const { NAME_OWNER, PROVIDER_LOGO, modelIconSources } = await import(await moduleUrl("src/lib/model-icons.ts", { "@/lib/hub-avatar-owners": owners }));

const logos = new URL("public/model-logos/", root);
const files = new Set((await readdir(logos, { recursive: true })).map((file) => `/model-logos/${file}`));
/** The publisher whose logo a model gets, or the file name of a logo that is not from Hugging Face. */
const logoOf = (name, provider) => modelIconSources(null, provider, name)[0]?.replace("/model-logos/", "").replace(/^huggingface\/(.+)\.webp$/, "$1");

test("a model gets the logo of its maker from its name alone", () => {
  const makers = {
    "deepseek-v3": "deepseek-ai", "DeepSeek-R1-Distill-Qwen-32B": "deepseek-ai", "qwen3-vl": "qwen", "QwQ-32B": "qwen",
    "glm-5": "zai-org", "kimi-k2.5": "moonshotai", "claude-sonnet-4": "anthropic", "gemini-2.5-flash": "google", "gemma-4-31b-it": "google",
    "llama-4-maverick": "meta-llama", "Muse-Glimmer-30B": "meta-models", "Ministral-3-8B-Instruct-2512": "mistralai", "devstral-small": "mistralai",
    "grok-4": "xai-org", "command-a-03-2025": "coherelabs", "gpt-oss-120b": "openai", "gpt-4.1": "openai", "whisper-large-v3": "openai",
    "Llama-3.1-Nemotron-70B-Instruct": "nvidia", "Hermes-4-Llama-3.1-70B": "nousresearch", "phi-4-mini-instruct": "microsoft", "MiniMax-M3": "minimaxai",
    "EXAONE-4.0-32B": "lgai-exaone", "solar-pro2": "upstage", "HyperCLOVAX-SEED-Think-32B": "naver-hyperclovax", "kanana-2-30b-a3b": "kakaocorp",
    "A.X-4.0-Light": "skt", "Midm-2.0-Base": "k-intelligence", "granite-4.0-h-small": "ibm-granite", "ERNIE-4.5-21B-A3B-PT": "baidu",
    "Hunyuan-A13B-Instruct": "tencent", "Hy4-Flash": "tencent", "step-3.5-flash": "stepfun-ai", "MiMo-V2.5-Pro": "xiaomimimo", "InternVL3_5-8B": "opengvlab",
    "Intern-S2-397B": "internlm", "LFM2.5-8B-A1B": "liquidai", "MiniCPM-V-4.6": "openbmb", "Seed-OSS-36B-Instruct": "bytedance-seed", "bge-m3": "baai",
    "jina-embeddings-v5-text-small": "jinaai", "Laguna-M.1": "poolside", "Inkling-2-Small": "thinkingmachines", "Ling-3.0-flash": "inclusionai",
    "Trinity-Large-Thinking": "arcee-ai", "OLMo-3-32B": "allenai", "Mellum2-12B-A2.5B-Instruct": "jetbrains", "K2-Horizon-32B": "ifm",
    "Voxtral-Mini-4B-Realtime-2602": "mistralai", "pixtral-12b": "mistralai", "Mixtral-8x22B-v0.1": "mistralai", "bge-multilingual-gemma2": "baai",
    "MiMo-V2.6-Distill-Qwen-9B": "xiaomimimo", "cohere-transcribe-2.0": "coherelabs", "SmolLM2-135M-Instruct": "huggingfacetb", "Nanbeige4.3-3B": "nanbeige",
    "Ornith-1.5-9B": "ornith-ai", "mxbai-embed-large-v1": "mixedbread-ai", "sonar-pro": "perplexity-ai", "parakeet-tdt-0.6b-v3": "nvidia",
    "Qwen3.5-27B-GPTQ-Int4": "qwen", "chatgpt-4o-latest": "openai",
  };
  for (const [name, maker] of Object.entries(makers)) assert.equal(logoOf(name, "hosted_vllm"), maker, name);
});

test("the maker counts, not the host or whoever packed the model again", () => {
  assert.equal(logoOf("bedrock/zai.glm-5", "bedrock_converse"), "zai-org");
  assert.equal(logoOf("nvidia/Qwen3.5-397B-A17B-NVFP4", "hosted_vllm"), "qwen");
  assert.equal(logoOf("RedHatAI/Kimi-K2.6-FP8-BLOCK", "hosted_vllm"), "moonshotai");
});

test("a name that says nothing falls back to its publisher, then to the provider", () => {
  assert.equal(logoOf("fishaudio/s2-pro", "hosted_vllm"), "fishaudio");
  assert.equal(logoOf("hosted_vllm/FishAudio/s2-pro", "hosted_vllm"), "fishaudio");
  assert.equal(logoOf("our-own-model", "hosted_vllm"), "vllm.png");
  assert.equal(logoOf("our-own-model", "Groq"), "groq");
  assert.equal(logoOf("our-own-model", null), undefined);
  assert.equal(logoOf(null, null), undefined);
});

test("a word that only contains the name of a family is not that family", () => {
  for (const name of ["dolphin-helper", "monitoring-1", "sampling-2", "lockstep-3", "bayi-1", "superfluxion", "insolarity"]) assert.equal(logoOf(name), undefined, name);
});

test("a way to pack a model and a GPT of someone else are not OpenAI", () => {
  for (const name of ["Wizard-Vicuna-30B-Uncensored-GPTQ", "our-own-model-gptq-int4", "gpt-j-6b", "gpt-neox-20b", "GPT-NeoXT-Chat-Base-20B"]) assert.equal(logoOf(name), undefined, name);
});

test("no model in the recipe data gets the logo of another maker", async () => {
  const data = new URL("../backend/app/services/data/", root);
  const packers = new Set(["nvidia", "redhatai", "amd", "amead10", "embeddedllm", "gpustack", "hugging-quants", "inferact", "infomaniak-ai", "lightseekorg", "mlx-community"]);
  let seen = 0;
  for (const file of ["recipe_throughput_models.json", "kv_reference_models.json", "speculative_cost_profiles.json"]) {
    for (const [, owner, model] of (await readFile(new URL(file, data), "utf8")).matchAll(/"([\w-]+)\/([\w.-]+)"/g)) {
      if (packers.has(owner.toLowerCase())) continue;
      seen += 1;
      assert.ok([undefined, owner.toLowerCase()].includes(logoOf(model)), `${owner}/${model} got ${logoOf(model)}`);
      assert.equal(logoOf(`${owner}/${model}`), owner.toLowerCase());
    }
  }
  assert.ok(seen > 300, `only ${seen} models read`);
});

test("an icon set by hand comes first and the logo of the portal stands in when it does not load", () => {
  const address = "https://example.com/icon.png";
  assert.deepEqual(modelIconSources(address, "hosted_vllm", "glm-5"), [address, "/model-logos/huggingface/zai-org.webp"]);
  assert.deepEqual(modelIconSources(address, null, "our-own-model"), [address]);
  assert.deepEqual(modelIconSources(" ", null, "our-own-model"), []);
});

test("a publisher is found in any case and under the name it had before", () => {
  assert.equal(hubLogo(" DeepSeek-AI "), "/model-logos/huggingface/deepseek-ai.webp");
  assert.equal(hubLogo("THUDM"), hubLogo("zai-org"));
  assert.equal(hubLogo("rednote-hilab"), hubLogo("dots-studio"));
  assert.equal(hubLogo("CohereForAI"), hubLogo("CohereLabs"));
  assert.equal(hubLogo("LLM360"), hubLogo("IFM"));
  assert.equal(hubLogo("nobody-we-know"), undefined);
  assert.equal(hubLogo(undefined), undefined);
});

test("every logo is a file of the portal and no file is left over", async () => {
  const used = new Set([...hubAvatarOwners].map(hubLogo));
  for (const [, owner] of NAME_OWNER) assert.ok(hubAvatarOwners.has(owner), `${owner} has no logo`);
  for (const [provider, logo] of Object.entries(PROVIDER_LOGO)) {
    assert.ok(logo.includes(".") || hubAvatarOwners.has(logo), `${provider} has no logo`);
    used.add(modelIconSources(null, provider, null)[0]);
  }
  for (const logo of used) assert.ok(files.has(logo), `${logo} is missing`);
  for (const file of files) if (/\.\w+$/.test(file)) assert.ok(used.has(file), `${file} is not used`);
});

test("the record says where each Hugging Face logo came from", async () => {
  const record = JSON.parse(await readFile(new URL("scripts/hub-logos.json", root), "utf8"));
  assert.deepEqual(Object.keys(record), [...hubAvatarOwners].sort(), "run `node scripts/update-hub-logos.mjs`");
  for (const [owner, { page, picture }] of Object.entries(record)) {
    assert.equal(page.toLowerCase(), `https://huggingface.co/${owner}`);
    assert.match(picture, /^https:\/\/cdn-avatars\.huggingface\.co\//, owner);
    const file = await readFile(new URL(`huggingface/${owner}.webp`, logos));
    assert.equal(file.toString("latin1", 8, 12), "WEBP", owner);
  }
});

test("a see-through mark that a theme would swallow gets a tile behind it", () => {
  const picture = (mark, share) => Buffer.from(Array.from({ length: 100 }, (_, at) => (at < share ? [...mark, 255] : [0, 0, 0, 0])).flat());
  assert.equal(tileFor(picture([0, 0, 0], 30)), "#ffffff");
  assert.equal(tileFor(picture([255, 255, 255], 30)), "#18181b");
  assert.equal(tileFor(picture([240, 80, 60], 30)), null);
  assert.equal(tileFor(picture([0, 0, 0], 90)), null, "a mark on its own plate brings its background along");
});
