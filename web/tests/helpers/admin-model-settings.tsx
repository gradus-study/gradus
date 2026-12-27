// MIT-licensed project file (not derived from DeepTutor sources).
// A model catalog and a stand-in settings store for the admin model tests.

import { vi } from "vitest";
import type { Catalog, SettingsContextValue } from "@/features/settings/store/SettingsStore";
import type { CatalogProfile } from "@/lib/model-catalog-types";
import { reconcileRegistrySave, type RegistryEdit } from "@/lib/provider-registry";
export const adminTest = { live: undefined as unknown as Catalog, mocks: { settings: {} as SettingsContextValue, save: vi.fn() } };

export function fixture(): Catalog {
  const services = Object.fromEntries(
    [
      "llm",
      "task",
      "embedding",
      "search",
      "tts",
      "stt",
    ].map((service) => [
      service,
      { active_profile_id: null, active_model_id: null, profiles: [] },
    ]),
  ) as unknown as Catalog["services"];
  services.llm = {
    active_profile_id: "llm-profile",
    active_model_id: "ds-flash",
    profiles: [
      {
        id: "llm-profile",
        name: "DeepSeek",
        connection_id: "c1",
        binding: "deepseek",
        api_key: "***",
        base_url: "",
        api_version: "",
        models: [
          {
            id: "ds-flash",
            name: "DS Flash",
            model: "deepseek-flash",
          },
        ],
      },
    ],
  };
  services.embedding = {
    active_profile_id: "emb-profile",
    active_model_id: "emb",
    profiles: [
      {
        id: "emb-profile",
        name: "DeepSeek",
        connection_id: "c1",
        binding: "deepseek",
        api_key: "***",
        base_url: "",
        api_version: "",
        models: [
          {
            id: "emb",
            name: "Embedding",
            model: "text-embedding-3-small",
          },
        ],
      },
    ],
  };
  return {
    version: 1,
    connections: [
      {
        id: "c1",
        name: "DeepSeek",
        provider: "deepseek",
        api_key: "***",
        base_url: "",
        api_version: "",
        api_format: "auto",
      },
      {
        id: "c2",
        name: "Custom gateway",
        provider: "custom",
        api_key: "",
        base_url: "https://gateway.test/v1",
        api_version: "",
        api_format: "openai_chat",
      },
    ],
    services,
  };
}

export const providerCatalog = {
  llm: [
    {
      value: "deepseek",
      label: "DeepSeek",
      base_url: "https://api.deepseek.com",
      default_model: "deepseek-chat",
      api_formats: ["auto", "openai_chat", "openai_responses"],
      default_api_format: "auto",
      status: "supported" as const,
    },
    { value: "custom", label: "Custom", base_url: "" },
  ],
  task: [],
  embedding: [
    {
      value: "deepseek",
      label: "DeepSeek",
      base_url: "https://api.deepseek.com",
      default_model: "deepseek-embedding",
    },
  ],
  search: [],
  tts: [],
  stt: [],
};

export function showSettings(overrides: Record<string, unknown> = {}) {
  adminTest.mocks.settings = {
    catalog: adminTest.live,
    catalogEditable: true,
    providers: providerCatalog,
    connectionTargets: [],
    modelTests: {},
    testRunning: null,
    taskKinds: [],
    saveRegistry: adminTest.mocks.save,
    saveRegistryWithStatus: adminTest.mocks.save,
    runDetailedTest: vi.fn(),
    ...overrides,
  } as unknown as SettingsContextValue;
}

/**
 * Stand in for the settings store: apply the edit to the live catalog the way
 * the backend does, then publish the saved catalog directly.
 */
export function saveThroughStore() {
  adminTest.mocks.save.mockImplementation(async (edit: RegistryEdit) => {
    const saved = structuredClone(adminTest.mocks.settings.catalog);
    if (edit.kind === "provider" && edit.ref?.connection_id && edit.fields) {
      const conn = saved.connections?.find(
        (item) => item.id === edit.ref?.connection_id,
      );
      if (conn) Object.assign(conn, structuredClone(edit.fields));
    }
    const bucket = edit.service ? saved.services[edit.service] : null;
    if (bucket && edit.profile_id) {
      let profile = bucket.profiles.find(
        (item) => item.id === edit.profile_id,
      );
      if (edit.kind === "model" && edit.model && !edit.delete) {
        if (!profile) {
          profile = {
            id: edit.profile_id,
            name: "DeepSeek",
            binding: edit.model.provider_ref?.binding ?? "deepseek",
            provider_ref: edit.model.provider_ref,
            models: [],
          } as unknown as CatalogProfile;
          bucket.profiles.push(profile);
        }
        const existing = profile.models.find(
          (item) => item.id === edit.model?.id,
        );
        if (existing) Object.assign(existing, structuredClone(edit.model));
        else profile.models.push(structuredClone(edit.model));
        if (!bucket.active_profile_id) {
          bucket.active_profile_id = profile.id;
          bucket.active_model_id = edit.model.id;
        }
      } else if (edit.kind === "default" && profile) {
        bucket.active_profile_id = profile.id;
        bucket.active_model_id = edit.model_id ?? null;
      } else if (edit.delete && edit.kind === "model" && profile) {
        profile.models = profile.models.filter(
          (item) => item.id !== edit.model_id,
        );
        if (!profile.models.length && profile.provider_ref)
          bucket.profiles = bucket.profiles.filter(
            (item) => item.id !== profile?.id,
          );
        if (bucket.active_model_id === edit.model_id)
          bucket.active_model_id = profile.models[0]?.id ?? null;
        if (
          !bucket.profiles.some(
            (item) => item.id === bucket.active_profile_id,
          )
        ) {
          bucket.active_profile_id = bucket.profiles[0]?.id ?? null;
          bucket.active_model_id = bucket.profiles[0]?.models[0]?.id ?? null;
        }
      }
    }
    const nextCatalog = reconcileRegistrySave(
      adminTest.mocks.settings.catalog,
      adminTest.mocks.settings.catalog,
      saved,
      edit,
    );
    adminTest.mocks.settings = { ...adminTest.mocks.settings, catalog: nextCatalog };
    return { ok: true, message: null };
  });
}

export function resetAdminTest() {
  adminTest.live = fixture();
  adminTest.mocks.save.mockReset();
  adminTest.mocks.save.mockResolvedValue({ ok: true, message: null });
  window.history.replaceState(null, "", "/admin/connections");
  vi.stubGlobal("matchMedia", () => ({
    matches: false,
    media: "",
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    onchange: null,
    dispatchEvent: () => false,
  }));
}
