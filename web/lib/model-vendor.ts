// MIT-licensed project file (not derived from DeepTutor sources).

/**
 * The vendor a model id names.
 *
 * The model reaches us through an OpenAI-compatible gateway, so the configured
 * provider is the gateway and says nothing about who trained the model. The id
 * still carries that: `openrouter/deepseek/deepseek-chat` names DeepSeek, and
 * `qwen-flash` names Qwen, whatever gateway serves them.
 */
export type ModelVendor =
  | "openai"
  | "anthropic"
  | "gemini"
  | "deepseek"
  | "qwen"
  | "zhipu"
  | "doubao"
  | "xiaomi_mimo"
  | "mistral";

const VENDOR_WORDS: ReadonlyArray<{
  vendor: ModelVendor;
  words: readonly string[];
}> = [
  { vendor: "openai", words: ["gpt", "o1", "o3", "o4", "openai"] },
  { vendor: "anthropic", words: ["claude"] },
  { vendor: "gemini", words: ["gemini"] },
  { vendor: "deepseek", words: ["deepseek"] },
  { vendor: "qwen", words: ["qwen"] },
  { vendor: "zhipu", words: ["glm"] },
  { vendor: "doubao", words: ["doubao"] },
  { vendor: "xiaomi_mimo", words: ["mimo"] },
  { vendor: "mistral", words: ["mistral"] },
];

/**
 * Resolve a model id to a bundled vendor mark (a `provider-branding` key), or
 * `null` when the id names no vendor we know. Path and naming prefixes are
 * ignored because the id is matched word by word, case-insensitively.
 */
export function detectModelVendor(modelId?: string | null): ModelVendor | null {
  const id = modelId?.trim();
  if (!id) return null;
  const tokens = id.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
  for (const { vendor, words } of VENDOR_WORDS) {
    for (const word of words) {
      for (const token of tokens) {
        if (token === word) return vendor;
        // Version numbers often stick to the name: qwen3, gpt4o, glm4.
        if (token.startsWith(word) && /^\d/.test(token.slice(word.length))) {
          return vendor;
        }
      }
    }
  }
  return null;
}
