import { hubLogo } from "@/lib/hub-avatar-owners";

/**
 * The logo of each litellm_provider: a publisher of hub-avatar-owners.ts, or a file of public/model-logos/ for
 * the few that have no logo on Hugging Face. The providers are those of LiteLLM's own dashboard
 * (ui/litellm-dashboard/src/components/provider_info_helpers.tsx).
 */
export const PROVIDER_LOGO: Record<string, string> = {
  a2a_agent: "a2a_agent.png",
  ai21: "ai21labs",
  ai21_chat: "ai21labs",
  aiml: "aimlapi",
  aiohttp_openai: "openai",
  anthropic: "anthropic",
  anthropic_text: "anthropic",
  assemblyai: "assemblyai",
  azure: "microsoft_azure.svg",
  azure_ai: "microsoft_azure.svg",
  azure_text: "microsoft_azure.svg",
  baseten: "baseten",
  bedrock: "bedrock.svg",
  bedrock_converse: "bedrock.svg",
  bedrock_mantle: "bedrock.svg",
  cerebras: "cerebras",
  cloudflare: "cloudflare",
  codestral: "mistralai",
  cohere: "coherelabs",
  cohere_chat: "coherelabs",
  cometapi: "cometapi.svg",
  cursor: "cursor.svg",
  dashscope: "qwen",
  databricks: "databricks",
  deepgram: "deepgram",
  deepinfra: "deepinfra",
  deepseek: "deepseek-ai",
  elevenlabs: "elevenlabs",
  fal_ai: "fal",
  featherless_ai: "featherless-ai",
  fireworks_ai: "fireworks-ai",
  friendliai: "friendliai",
  gemini: "google",
  github_copilot: "github_copilot.svg",
  groq: "groq",
  hosted_vllm: "vllm.png",
  huggingface: "huggingface.svg",
  hyperbolic: "hyperbolic",
  infinity: "infinity.png",
  jina_ai: "jinaai",
  lambda_ai: "lambda",
  lm_studio: "lmstudio-ai",
  meta_llama: "meta-llama",
  minimax: "minimaxai",
  mistral: "mistralai",
  moonshot: "moonshotai",
  morph: "morph.svg",
  nebius: "nebius",
  novita: "novita",
  nvidia_nim: "nvidia",
  oci: "oracle",
  ollama: "ollama.svg",
  ollama_chat: "ollama.svg",
  oobabooga: "openai",
  openai: "openai",
  openai_like: "openai",
  openrouter: "openrouter",
  perplexity: "perplexity-ai",
  qwen: "qwen",
  recraft: "recraft.svg",
  replicate: "replicate",
  sagemaker: "bedrock.svg",
  sagemaker_chat: "bedrock.svg",
  sambanova: "sambanovasystems",
  sap: "sap",
  snowflake: "snowflake",
  "text-completion-codestral": "mistralai",
  "text-completion-openai": "openai",
  together_ai: "togethercomputer",
  topaz: "topaz.svg",
  triton: "nvidia",
  v0: "v0.svg",
  vercel_ai_gateway: "vercel",
  vertex_ai: "google",
  vertex_ai_beta: "google",
  vllm: "vllm.png",
  volcengine: "volcengine.png",
  voyage: "voyageai",
  watsonx: "ibm",
  watsonx_text: "ibm",
  xai: "xai-org",
  xinference: "xinference.svg",
  zai: "zai-org",
};

/**
 * The maker that a model name gives away, as a publisher of hub-avatar-owners.ts. The first match wins, so a
 * family stands before the one it is built on: a Nemotron or a Hermes can have "Llama" in its name too.
 * `(?<![a-z])` keeps a short name from matching inside a word, as "phi" would in "dolphin".
 */
export const NAME_OWNER: ReadonlyArray<readonly [RegExp, string]> = [
  [/deepseek/, "deepseek-ai"],
  [/nemotron|parakeet|(?<![a-z])cosmos-?\d/, "nvidia"],
  [/(?<![a-z])hermes-?\d/, "nousresearch"],
  [/(?<![a-z])bge-/, "baai"],
  [/(?<![a-z])mimo-/, "xiaomimimo"],
  [/kimi|moonshot/, "moonshotai"],
  [/glm/, "zai-org"],
  [/qwen|qwq|qvq/, "qwen"],
  [/claude/, "anthropic"],
  [/gemini|gemma/, "google"],
  [/exaone/, "lgai-exaone"],
  [/(?<![a-z])solar(?![a-z])/, "upstage"],
  [/hyperclova/, "naver-hyperclovax"],
  [/kanana/, "kakaocorp"],
  [/(?<![a-z])a\.x-/, "skt"],
  [/(?<![a-z])mi:?dm/, "k-intelligence"],
  [/minimax/, "minimaxai"],
  [/granite/, "ibm-granite"],
  [/(?<![a-z])phi-?\d/, "microsoft"],
  [/(?<![a-z])ernie/, "baidu"],
  [/paddleocr/, "paddlepaddle"],
  [/hunyuan|(?<![a-z])hy\d/, "tencent"],
  [/(?<![a-z])step-?\d/, "stepfun-ai"],
  [/internvl/, "opengvlab"],
  [/internlm|(?<![a-z])intern-s\d/, "internlm"],
  [/(?<![a-z])lfm-?\d/, "liquidai"],
  [/minicpm|voxcpm/, "openbmb"],
  [/seed-oss/, "bytedance-seed"],
  [/(?<![a-z])(ling|ring)-\d/, "inclusionai"],
  [/longcat/, "meituan-longcat"],
  [/(?<![a-z])dots(\.|\d)/, "dots-studio"],
  [/(?<![a-z])jina-/, "jinaai"],
  [/(?<![a-z])mxbai-/, "mixedbread-ai"],
  [/(?<![a-z])muse-/, "meta-models"],
  [/(?<![a-z])inkling/, "thinkingmachines"],
  [/(?<![a-z])laguna/, "poolside"],
  [/(?<![a-z])trinity-/, "arcee-ai"],
  [/(?<![a-z])mellum/, "jetbrains"],
  [/(?<![a-z])(k2-(horizon|think)|jais)/, "ifm"],
  [/(?<![a-z])plamo/, "pfnet"],
  [/olmo/, "allenai"],
  [/(?<![a-z])falcon/, "tiiuae"],
  [/(?<![a-z])jamba/, "ai21labs"],
  [/starcoder/, "bigcode"],
  [/nanbeige/, "nanbeige"],
  [/(?<![a-z])ornith/, "ornith-ai"],
  [/(?<![a-z])smol(lm|vlm)/, "huggingfacetb"],
  [/(?<![a-z])(sonar(?![a-z])|pplx-)/, "perplexity-ai"],
  [/(mi|mini|magi|dev|code)stral|(mix|pix|vox)tral/, "mistralai"],
  [/llama/, "meta-llama"],
  [/grok/, "xai-org"],
  [/cohere|(?<![a-z])(command|aya)-/, "coherelabs"],
  // GPTQ is a way to quantize a model, and GPT-J and GPT-NeoX are not by OpenAI.
  [/gpt(?!q|-j|-?neo)|(?<![a-z])whisper/, "openai"],
];

function automaticLogo(provider: string | null | undefined, modelName: string | null | undefined): string | undefined {
  const name = modelName?.toLowerCase() ?? "";
  const maker = NAME_OWNER.find(([pattern]) => pattern.test(name))?.[1];
  if (maker) return hubLogo(maker);

  // "publisher/model", perhaps with the route before it, as in "hosted_vllm/publisher/model".
  const publisher = name.split("/").slice(0, -1).reverse().find(hubLogo);
  if (publisher) return hubLogo(publisher);

  const logo = PROVIDER_LOGO[provider?.toLowerCase() ?? ""];
  return logo?.includes(".") ? `/model-logos/${logo}` : hubLogo(logo);
}

/**
 * The pictures to try for a model, best first: the icon set in the catalog, then the logo the portal picks.
 * It picks the maker in the model name, so a GLM on Bedrock has the logo of Z.ai and not of the host, then the
 * publisher in front of the name, then the provider. An icon on an outside address does not load where the
 * portal has no internet, and the second one stands in.
 */
export function modelIconSources(
  iconUrl: string | null | undefined,
  litellmProvider: string | null | undefined,
  modelName?: string | null,
): string[] {
  return [iconUrl?.trim(), automaticLogo(litellmProvider, modelName)].filter((source): source is string => Boolean(source));
}
