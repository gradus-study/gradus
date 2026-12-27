// MIT-licensed project file (not derived from DeepTutor sources).
// A model catalog and a recorder of what a select shows, for the select tests.

import { cleanup } from "@testing-library/react";
import { invalidateLLMOptionsCache } from "@/lib/llm-options";
import { defaultCatalog, useSettings, type Catalog } from "@/features/settings/store/SettingsStore";
import { useEffect } from "react";
import { vi } from "vitest";

vi.mock("next/dynamic", () => ({
  default: () => () => <div data-testid="code-preview" />,
}));

export function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

export function requestUrl(input: RequestInfo | URL): string {
  const raw =
    typeof input === "string"
      ? input
      : input instanceof URL
        ? input.toString()
        : input.url;
  return new URL(raw, "http://localhost").pathname;
}

export function makeCatalog(): Catalog {
  const catalog = defaultCatalog();
  catalog.connections = [
    {
      id: "conn-1",
      name: "OpenAI",
      provider: "openai",
      api_key: "***",
      base_url: "https://api.openai.com/v1",
      api_version: "",
      api_format: "auto",
    },
    {
      id: "conn-2",
      name: "DeepSeek",
      provider: "deepseek",
      api_key: "***",
      base_url: "https://api.deepseek.com",
      api_version: "",
      api_format: "auto",
    },
  ];
  catalog.services.llm = {
    active_profile_id: "llm-prof-1",
    active_model_id: "llm-mod-1",
    profiles: [
      {
        id: "llm-prof-1",
        name: "OpenAI",
        binding: "openai",
        base_url: "https://api.openai.com/v1",
        api_key: "",
        api_version: "",
        provider_ref: { connection_id: "conn-1", binding: "openai" },
        models: [
          {
            id: "llm-mod-1",
            name: "GPT",
            model: "gpt-4o",
            reasoning_effort: "",
            capabilities: {},
          },
          {
            id: "llm-mod-2",
            name: "GPT Mini",
            model: "gpt-4o-mini",
            reasoning_effort: "",
          },
        ],
      },
    ],
  };
  catalog.services.embedding = {
    active_profile_id: "emb-prof-1",
    active_model_id: "emb-mod-1",
    profiles: [
      {
        id: "emb-prof-1",
        name: "OpenAI",
        binding: "openai",
        base_url: "https://api.openai.com/v1",
        api_key: "",
        api_version: "",
        provider_ref: { connection_id: "conn-1", binding: "openai" },
        models: [
          {
            id: "emb-mod-1",
            name: "Embed Small",
            model: "text-embedding-3-small",
          },
        ],
      },
    ],
  };
  catalog.services.search = {
    active_profile_id: "search-prof-1",
    profiles: [
      {
        id: "search-prof-1",
        name: "Search",
        binding: "openai",
        provider_ref: { connection_id: "conn-1", binding: "openai" },
        base_url: "",
        api_key: "",
        api_version: "",
        models: [],
      },
    ],
  };
  return catalog;
}

export const PROVIDERS = {
  llm: [
    {
      value: "openai",
      label: "OpenAI",
      base_url: "https://api.openai.com/v1",
      api_formats: ["auto", "openai_chat", "openai_responses"],
      default_api_format: "auto",
    },
    {
      value: "deepseek",
      label: "DeepSeek",
      base_url: "https://api.deepseek.com",
      api_formats: ["auto", "openai_chat"],
      default_api_format: "auto",
    },
  ],
  task: [],
  embedding: [
    {
      value: "openai",
      label: "OpenAI",
      base_url: "https://api.openai.com/v1",
    },
  ],
  search: [],
  tts: [],
  stt: [],
};

export function SettingsCapture({
  onValue,
}: {
  onValue: (s: ReturnType<typeof useSettings>) => void;
}) {
  const value = useSettings();
  useEffect(() => {
    onValue(value);
  }, [onValue, value]);
  return null;
}

export function createSelectRecorder(getSelect: () => HTMLSelectElement | null) {
  const values: string[] = [];
  const disabledStates: boolean[] = [];
  return {
    values,
    disabledStates,
    onRender: () => {
      const el = getSelect();
      if (el) {
        values.push(el.value);
        disabledStates.push(el.disabled);
      }
    },
  };
}

export function resetSettingsTest() { localStorage.clear(); invalidateLLMOptionsCache(); }
export function cleanupSettingsTest() { cleanup(); vi.unstubAllGlobals(); }
