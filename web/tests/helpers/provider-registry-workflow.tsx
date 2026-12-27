// Modified by the Gradus project, 2026.
// A server and a mounted models page for the provider registry tests.

import { expect } from "vitest";
import { useEffect } from "react";
import { render, waitFor } from "@testing-library/react";
import type {
  Catalog, CatalogModel, CatalogProfile, ServiceName, SettingsContextValue,
} from "@/features/settings/store/SettingsStore";
import { SettingsProvider, useSettings } from "@/features/settings/store/SettingsStore";
import { ModelsWorkspace } from "@/components/settings/ModelsWorkspace";
import {
  AppShellTestProvider, jsonResponse, stubFetch, type RecordedFetch,
} from "@/tests/helpers/boundary";
export const registryTest = { live: undefined as unknown as Catalog, settingsState: undefined as unknown as SettingsContextValue, providerOverrides: {} as Partial<SettingsContextValue["providers"]>, calls: [] as RecordedFetch[], fetchSpy: undefined as unknown as ReturnType<typeof stubFetch>["fetchSpy"], probeHandler: null as ((req: RecordedFetch) => Response | Promise<Response>) | null };

export function fixture(): Catalog {
  const services = Object.fromEntries(
    [
      "llm",
      "task",
      "embedding",
      "search",
      "tts",
      "stt",
    ].map((s) => [
      s,
      { active_profile_id: null, active_model_id: null, profiles: [] },
    ]),
  ) as unknown as Catalog["services"];
  services.llm = {
    active_profile_id: "legacy",
    active_model_id: "one",
    profiles: [
      {
        id: "legacy",
        name: "My account",
        binding: "custom",
        api_key: "***",
        base_url: "https://example.test/v1",
        api_version: "",
        models: [
          {
            id: "one",
            name: "One",
            model: "model-one",
            context_window: "64000",
          },
          {
            id: "two",
            name: "Two",
            model: "model-two",
            context_window: "128000",
          },
        ],
      },
    ],
  };
  services.search = {
    active_profile_id: "search",
    profiles: [
      {
        id: "search",
        name: "Search account",
        provider: "tavily",
        api_key: "***",
        base_url: "",
        api_version: "",
        models: [],
      },
    ],
  };
  return { version: 1, connections: [], services };
}

/** A vendor no service table vouches for, on a connection shared across pages. */
export const xai = () => ({
  id: "x",
  name: "xAI",
  provider: "xai",
  api_key: "***",
  base_url: "https://api.x.ai/v1",
  api_version: "",
});

export function HarnessBody({
  page,
}: {
  page: "llm" | "embedding" | "search" | "voice";
}) {
  const value = useSettings();
  useEffect(() => {
    registryTest.settingsState = value;
  }, [value]);
  if (value.settingsLoading) return null;
  return <ModelsWorkspace page={page} />;
}

export function Harness({
  page,
}: {
  page: "llm" | "embedding" | "search" | "voice";
}) {
  return (
    <AppShellTestProvider>
      <SettingsProvider>
        <HarnessBody page={page} />
      </SettingsProvider>
    </AppShellTestProvider>
  );
}

export async function mountHarness(
  page: "llm" | "embedding" | "search" | "voice",
  providerOptions?: Partial<SettingsContextValue["providers"]>,
) {
  registryTest.providerOverrides = providerOptions ?? {};
  const view = render(<Harness page={page} />);
  await waitFor(() => expect(registryTest.settingsState?.settingsLoading).toBe(false));
  return view;
}

export const registrySaves = () =>
  registryTest.calls.filter(
    (c) => c.pathname === "/api/settings/apply/registry" && c.method === "POST",
  );

export function resetRegistryTest() {
  registryTest.live = fixture();
  registryTest.providerOverrides = {};
  registryTest.probeHandler = null;
  window.history.replaceState(null, "", "/settings/llm");

  const stub = stubFetch((req) => {
    if (req.pathname === "/api/settings" && req.method === "GET") {
      return jsonResponse({
        ui: {
          theme: "system",
          language: "en",
          response_language: "en",
          code_block_theme: "github-dark",
          code_block_show_line_numbers: false,
          code_block_wrap_long_lines: true,
          content_font_scale: 100,
          content_line_spacing: "normal",
        },
        catalog: structuredClone(registryTest.live),
        providers: {
          llm: [{ value: "custom", label: "Custom", base_url: "" }],
          task: [],
          embedding: [],
          search: [{ value: "tavily", label: "Tavily", requires_api_key: true }],
          tts: [],
          stt: [],
          ...registryTest.providerOverrides,
        },
        connection_targets: [],
      });
    }
    if (req.pathname === "/api/settings/apply/registry" && req.method === "POST") {
      const edit = req.json() as {
        kind: string;
        service?: ServiceName;
        profile_id?: string;
        model?: CatalogModel;
      };
      if (edit.kind === "model" && edit.service && edit.profile_id && edit.model) {
        const bucket = registryTest.live.services[edit.service];
        let profile = bucket.profiles.find(
          (p: CatalogProfile) => p.id === edit.profile_id,
        );
        if (!profile) {
          profile = {
            id: edit.profile_id,
            name: edit.model.provider_ref?.binding ?? "Provider",
            binding: edit.model.provider_ref?.binding ?? "custom",
            api_key: "",
            base_url: "",
            api_version: "",
            provider_ref: edit.model.provider_ref,
            models: [],
          };
          bucket.profiles.push(profile);
        }
        const existingIndex = profile.models.findIndex(
          (m: CatalogModel) => m.id === edit.model!.id,
        );
        if (existingIndex >= 0) profile.models[existingIndex] = edit.model;
        else profile.models.push(edit.model);
      }
      return jsonResponse({ catalog: structuredClone(registryTest.live) });
    }
    if (req.pathname === "/api/knowledge-bases/embedding-usage") {
      return jsonResponse({ knowledge_bases: [] });
    }
    if (req.pathname === "/api/settings/search-usage") {
      return jsonResponse({ providers: [] });
    }
    if (req.pathname === "/api/settings/test-provider" && req.method === "POST") {
      if (registryTest.probeHandler) return registryTest.probeHandler(req);
      return jsonResponse({ status: "connected", models: [] });
    }
    return undefined;
  });
  registryTest.calls = stub.calls;
  registryTest.fetchSpy = stub.fetchSpy;
}
