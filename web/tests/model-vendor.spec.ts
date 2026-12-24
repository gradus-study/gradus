import { describe, expect, it } from "vitest";
import { detectModelVendor, type ModelVendor } from "../lib/model-vendor";
import { providerIconSpec } from "../lib/provider-branding";

const CASES: Array<{ id: string; vendor: ModelVendor; file: string }> = [
  { id: "gpt-5", vendor: "openai", file: "openai.svg" },
  { id: "o1-preview", vendor: "openai", file: "openai.svg" },
  { id: "o3-mini", vendor: "openai", file: "openai.svg" },
  { id: "o4-mini", vendor: "openai", file: "openai.svg" },
  { id: "openai", vendor: "openai", file: "openai.svg" },
  { id: "openai/gpt-4o", vendor: "openai", file: "openai.svg" },
  { id: "claude-sonnet-4", vendor: "anthropic", file: "anthropic.svg" },
  { id: "gemini-2.5-flash", vendor: "gemini", file: "gemini-color.svg" },
  { id: "deepseek-chat", vendor: "deepseek", file: "deepseek-color.svg" },
  { id: "qwen-flash", vendor: "qwen", file: "qwen-color.svg" },
  { id: "glm-4.6", vendor: "zhipu", file: "zhipu-color.svg" },
  { id: "doubao-seed-1-6", vendor: "doubao", file: "doubao.png" },
  { id: "mimo-v2-flash", vendor: "xiaomi_mimo", file: "xiaomimimo.svg" },
  { id: "mistral-large-latest", vendor: "mistral", file: "mistral-color.svg" },
];

describe("model vendor detection", () => {
  it.each(CASES)("maps $id to $vendor", ({ id, vendor, file }) => {
    expect(detectModelVendor(id)).toBe(vendor);
    expect(providerIconSpec(detectModelVendor(id))?.file).toBe(file);
  });

  it("ignores case and gateway/path prefixes", () => {
    expect(detectModelVendor("openrouter/deepseek/deepseek-chat")).toBe(
      "deepseek",
    );
    expect(detectModelVendor("OpenRouter/Qwen/Qwen3-Max")).toBe("qwen");
    expect(detectModelVendor("SOME-GATEWAY/Claude-3-5-Sonnet")).toBe(
      "anthropic",
    );
    expect(detectModelVendor("Google/Gemini-Flash")).toBe("gemini");
  });

  it("recognizes vendor names with a glued version suffix", () => {
    expect(detectModelVendor("qwen3-max")).toBe("qwen");
    expect(detectModelVendor("gpt4o")).toBe("openai");
    expect(detectModelVendor("glm4.6")).toBe("zhipu");
  });

  it("keeps unknown models neutral instead of guessing a vendor", () => {
    for (const id of [
      undefined,
      null,
      "",
      "llama-3.1-70b",
      "my-gateway/model-x",
      "flash",
    ]) {
      expect(detectModelVendor(id)).toBeNull();
    }
  });
});
