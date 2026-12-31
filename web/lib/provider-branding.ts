// Modified by the Gradus project, 2026.
/** Provider presentation only. IDs, protocols and saved account names stay intact.
 * Asset provenance is recorded in public/provider-icons/sources.json. */
type ProviderIconSpec = { file: string; mono?: boolean };
export const PROVIDER_ICONS: Readonly<Record<string, ProviderIconSpec>> = {
  aliyun_iqs: { file: "alibabacloud-color.svg" },
  anthropic: { file: "anthropic.svg", mono: true },
  azure_openai: { file: "azure-color.svg" },
  bocha: { file: "bocha-color.svg" },
  brave: { file: "brave.svg" },
  dashscope: { file: "bailian-color.svg" },
  deepseek: { file: "deepseek-color.svg" },
  doubao: { file: "doubao.png" },
  edge: { file: "microsoft-color.svg" },
  you: { file: "youcom.ico" },
  exa: { file: "exa-color.svg" },
  firecrawl: { file: "firecrawl-color.svg" },
  gemini: { file: "gemini-color.svg" },
  groq: { file: "groq.svg", mono: true },
  jina: { file: "jina.svg", mono: true },
  minimax: { file: "minimax-color.svg" },
  mistral: { file: "mistral-color.svg" },
  openai: { file: "openai.svg", mono: true },
  openrouter: { file: "openrouter.svg", mono: true },
  perplexity: { file: "perplexity-color.svg" },
  qianfan: { file: "baiducloud-color.svg" },
  qwen: { file: "qwen-color.svg" },
  searxng: { file: "searxng.svg" },
  serper: { file: "serper.png" },
  serply: { file: "serply.png" },
  siliconflow: { file: "siliconcloud-color.svg" },
  tavily: { file: "tavily-color.svg" },
  vllm: { file: "vllm-color.svg" },
  volcengine_speech: { file: "volcengine-color.svg" },
  xiaomi_mimo: { file: "xiaomimimo.svg", mono: true },
  zhipu: { file: "zhipu-color.svg" },
};

const CHINESE_NAMES: Readonly<Record<string, { name: string; labels: string[] }>> = {
  siliconflow: {"name": "硅基流动", "labels": ["SiliconFlow"]},
  volcengine_speech: {"name": "火山引擎豆包语音", "labels": ["Volcengine Speech (Doubao)"]},
  deepseek: {"name": "深度求索", "labels": ["DeepSeek"]},
  zhipu: {"name": "智谱", "labels": ["Zhipu AI", "Zhipu"]},
  dashscope: {"name": "阿里云百炼", "labels": ["DashScope", "Aliyun DashScope"]},
  aliyun_iqs: {"name": "阿里云信息查询服务", "labels": ["Aliyun IQS"]},
  minimax: {"name": "稀宇科技", "labels": ["MiniMax"]},
  xiaomi_mimo: {"name": "小米 MiMo", "labels": ["Xiaomi MIMO", "Xiaomi MiMo"]},
  qianfan: {"name": "百度智能云千帆", "labels": ["Qianfan", "Baidu Qianfan"]},
  bocha: {"name": "博查", "labels": ["Bocha"]},
  doubao: {"name": "豆包", "labels": ["Doubao"]},
};

function providerBrandKey(provider?: string | null): string {
  return provider?.trim().toLowerCase() ?? "";
}

export function providerIconSpec(provider?: string | null): ProviderIconSpec | undefined {
  const key = providerBrandKey(provider);
  return Object.hasOwn(PROVIDER_ICONS, key) ? PROVIDER_ICONS[key] : undefined;
}

/** Chinese originals are presentation only and follow the active UI locale. */
export function formatProviderLabel(provider: string, label: string, language: string): string {
  const key = providerBrandKey(provider);
  const chinese = Object.hasOwn(CHINESE_NAMES, key) ? CHINESE_NAMES[key] : undefined;
  if (!chinese) return label;
  const suffix = `（${chinese.name}）`;
  const english = label.endsWith(suffix) ? label.slice(0, -suffix.length) : label;
  if (!/^zh(?:[-_]|$)/i.test(language)) return english;
  return english.includes(chinese.name) ? english : `${english}${suffix}`;
}

/** Enrich default account names while preserving names the user chose themselves. */
export function formatConfiguredProviderName(provider: string, name: string, language: string): string {
  const key = providerBrandKey(provider);
  const chinese = Object.hasOwn(CHINESE_NAMES, key) ? CHINESE_NAMES[key] : undefined;
  const english = formatProviderLabel(provider, name, "en");
  if (!chinese?.labels.some(label => label.toLowerCase() === english.trim().toLowerCase())) return name;
  return formatProviderLabel(provider, english, language);
}
