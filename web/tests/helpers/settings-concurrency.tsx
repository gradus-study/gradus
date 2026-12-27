// MIT-licensed project file (not derived from DeepTutor sources).
// A model catalog and held-back replies for the tests of simultaneous saves.

import { cleanup } from "@testing-library/react";
import { useEffect } from "react";
import { vi } from "vitest";
import { defaultCatalog, useSettings, type Catalog } from "@/features/settings/store/SettingsStore";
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
          },
        ],
      },
    ],
  };
  return catalog;
}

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

export function resetConcurrencyTest() { localStorage.clear(); }
export function cleanupConcurrencyTest() { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); }
