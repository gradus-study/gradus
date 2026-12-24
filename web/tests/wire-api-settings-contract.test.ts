// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

const ADVANCED = path.resolve(
  process.cwd(),
  "features/settings/admin/ProviderAdvancedFields.tsx",
);
const PROVIDERS = path.resolve(
  process.cwd(),
  "components/settings/admin/AdminProvidersWorkspace.tsx",
);
const CONTEXT = path.resolve(
  process.cwd(),
  "lib/model-catalog-types.ts",
);
const MAIN = path.resolve(
  process.cwd(),
  "components/settings/SettingsMain.tsx",
);
const EN = path.resolve(process.cwd(), "locales/en/app.json");
const ZH = path.resolve(process.cwd(), "locales/zh/app.json");

test("LLM-shaped profiles expose API formats supplied by provider metadata", () => {
  const advanced = readFileSync(ADVANCED, "utf8");
  const providers = readFileSync(PROVIDERS, "utf8");
  const context = readFileSync(CONTEXT, "utf8");

  assert.match(context, /api_formats\?: string\[\]/);
  assert.match(providers, /apiFormats=\{choice\?\.api_formats\}/);
  assert.match(providers, /api_format: apiFormat/);
  assert.match(advanced, /t\("Interface protocol"\)/);
  assert.match(advanced, /openai_chat: "OpenAI Chat Completions"/);
  assert.match(advanced, /openai_responses: "OpenAI Responses"/);
  assert.match(advanced, /anthropic: "Anthropic Messages"/);
});

test("API format settings copy stays in sync across locales", () => {
  const en = JSON.parse(readFileSync(EN, "utf8")) as Record<string, unknown>;
  const zh = JSON.parse(readFileSync(ZH, "utf8")) as Record<string, unknown>;
  const keys = [
    "API format",
    "Auto (recommended)",
    "OpenAI Chat Completions",
    "OpenAI Responses",
    "Anthropic Messages",
    "Chat Completions for most endpoints; Responses for OpenAI reasoning models, with fallback.",
    "Send every request to /v1/chat/completions.",
    "Send every request to /v1/responses. Endpoint errors are returned without falling back.",
    "Send every request as Anthropic Messages (/v1/messages).",
  ];

  for (const key of keys) {
    assert.equal(typeof en[key], "string", `missing English copy: ${key}`);
    assert.equal(typeof zh[key], "string", `missing Chinese copy: ${key}`);
  }
});

test("wire API settings remain usable on narrow viewports", () => {
  const advanced = readFileSync(ADVANCED, "utf8");
  const main = readFileSync(MAIN, "utf8");
  const pageLayout = readFileSync(
    path.resolve(process.cwd(), "components/layout/FeaturePage.tsx"),
    "utf8",
  );

  assert.match(advanced, /max-w-full/);
  assert.match(main, /<PageContainer/);
  assert.match(pageLayout, /min-w-0[^"]*px-6 md:px-9/);
});
