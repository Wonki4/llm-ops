/**
 * The publishers whose Hugging Face logo is bundled, in lower case. The files are in public/model-logos/huggingface/
 * and scripts/update-hub-logos.mjs writes them: run it after adding a name here, or to renew them all.
 */
export const hubAvatarOwners = new Set([
  "01-ai", "adventists-ai", "ai-sweden-models", "ai21labs", "ai4bharat", "aimlapi", "aisingapore",
  "alibaba-nlp", "allenai", "amazon", "amd", "answerdotai", "anthropic", "apple", "arcee-ai", "assemblyai",
  "atomicchat", "autotrust", "baai", "baidu", "bartowski", "baseten", "beomi", "bharatgenai", "bigcode",
  "bigscience", "black-forest-labs", "bosonai", "bsc-lt", "bytedance", "bytedance-seed", "cerebras",
  "cloudflare", "coherelabs", "cyankiwi", "databricks", "datalab-to", "deepgram", "deepinfra", "deepseek-ai",
  "dnotitia", "dots-studio", "dphn", "eleutherai", "elevenlabs", "embeddedllm", "essentialai", "etri-lirs",
  "facebook", "fal", "featherless-ai", "fireredteam", "fireworks-ai", "fishaudio", "flagopen", "friendliai",
  "funaudiollm", "furiosa-ai", "ggml-org", "google", "gpustack", "groq", "hcompany", "heegyu", "helsinki-nlp",
  "hugging-quants", "huggingfaceh4", "huggingfacem4", "huggingfacetb", "humain-ai", "hyperbolic", "ibm",
  "ibm-granite", "ibm-research", "ifm", "inclusionai", "inferact", "infomaniak-ai", "internlm", "ista-daslab",
  "janhq", "jetbrains", "jinaai", "k-intelligence", "kakaobrain", "kakaocorp", "konantech", "kotoba-tech",
  "krafton", "kwaipilot", "kyutai", "lambda", "lgai-exaone", "lightonai", "lightseekorg", "liquidai",
  "litert-community", "llm-jp", "lmms-lab", "lmstudio-ai", "lmstudio-community", "m-a-p", "meituan-longcat",
  "menlo", "meta-llama", "meta-models", "microsoft", "mindlab-research", "minimaxai", "mistral-community",
  "mistralai", "mixedbread-ai", "mlx-community", "moondream", "moonshotai", "moreh", "motif-technologies",
  "multiversecomputingcai", "nanbeige", "nanonets", "naver", "naver-hyperclovax", "nc-ai-consortium-vaetki",
  "ncsoft", "nebius", "neuralmagic", "nexaai", "nlpai-lab", "nomic-ai", "nota-ai", "nousresearch", "novita",
  "numind", "nvidia", "onnx-community", "open-orca", "open-r1", "open-thoughts", "openai", "openai-community",
  "openbmb", "openbuddy", "openchat", "opendatalab", "opengvlab", "openmoss-team", "openrouter", "oracle",
  "ornith-ai", "paddlepaddle", "perplexity-ai", "pfnet", "poolside", "primeintellect", "prism-ml",
  "prithivmlmods", "pyannote", "quantfactory", "qwen", "radixark", "recursivesi", "redhatai", "reflection",
  "rekaai", "replicate", "resembleai", "ricursiveai", "rinna", "rtzr", "salesforce", "saltlux",
  "sambanovasystems", "sap", "sarvamai", "sensenova", "sentence-transformers", "servicenow-ai", "sesame",
  "skt", "skywork", "snowflake", "stabilityai", "stepfun-ai", "swiss-ai", "systran", "t-tech", "tele-ai",
  "tencent", "tencent-hunyuan", "thebloke", "thinkingmachines", "tiiuae", "togethercomputer", "trillionlabs",
  "unsloth", "upstage", "utter-project", "vercel", "vllm-sr", "voyageai", "wan-ai", "writer", "wrtn",
  "xai-org", "xenova", "xhtoken", "xiaomimimo", "yandex", "yanolja", "zai-org", "zyphra",
]);

/** Publishers that Hugging Face now sends to another name. Recipes saved before still have the old one. */
const RENAMED = new Map([
  ["cohereforai", "coherelabs"],
  ["llm360", "ifm"],
  ["rednote-hilab", "dots-studio"],
  ["thudm", "zai-org"],
]);

/** The bundled logo of a Hugging Face publisher, or undefined when there is none. */
export function hubLogo(owner: string | null | undefined): string | undefined {
  const name = owner?.trim().toLowerCase() ?? "";
  const known = RENAMED.get(name) ?? name;
  return hubAvatarOwners.has(known) ? `/model-logos/huggingface/${known}.webp` : undefined;
}
