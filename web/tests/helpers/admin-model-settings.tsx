// MIT-licensed project file (not derived from DeepTutor sources).
// A model catalog and a stand-in settings server for the admin model tests.
// The real settings store runs; only its HTTP calls reach this server.

import type { ReactElement } from "react";
import { vi } from "vitest";
import type { Catalog } from "@/features/settings/store/SettingsStore";
import type { CatalogProfile, ProviderOption, ServiceName } from "@/lib/model-catalog-types";
import type { RegistryEdit } from "@/lib/provider-registry";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";
import { renderWithSettings } from "@/tests/helpers/settings-shell";

type RegistryReply = { ok: boolean; message: string | null };

export const adminTest = {
  live: undefined as unknown as Catalog,
  providers: undefined as unknown as Record<ServiceName, ProviderOption[]>,
  /** The server's registry endpoint: called with each edit the page saves, and answers whether it took. */
  registry: vi.fn<(edit: RegistryEdit) => Promise<RegistryReply>>(),
  /** Whether the server applies a saved edit to its catalog, or keeps the catalog as it was. */
  applies: false,
  calls: [] as RecordedFetch[],
};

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

/** Have the server apply each saved edit to its catalog, the way the backend does. */
export function saveThroughStore() {
  adminTest.applies = true;
}

/** Apply ``edit`` to ``catalog`` as the backend's registry endpoint does. */
function applyEdit(catalog: Catalog, edit: RegistryEdit): Catalog {
  const saved = structuredClone(catalog);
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
  return saved;
}

/** Show ``ui`` the way the app does: inside the app shell and the real settings store. */
export function renderAdmin(ui: ReactElement) {
  return renderWithSettings(ui, adminTest.calls);
}

function serveSettings() {
  const { calls } = stubFetch(async (request) => {
    if (request.pathname === "/api/settings" && request.method === "GET") {
      return jsonResponse({
        ui: { theme: "light", language: "en" },
        catalog: adminTest.live,
        providers: adminTest.providers,
        connection_targets: [],
        task_kinds: [],
      });
    }
    if (request.pathname === "/api/settings/apply/registry" && request.method === "POST") {
      const edit = request.json() as RegistryEdit;
      const reply = await adminTest.registry(edit);
      if (!reply.ok) return jsonResponse({ detail: reply.message ?? "rejected" }, 400);
      if (adminTest.applies) adminTest.live = applyEdit(adminTest.live, edit);
      return jsonResponse({ catalog: adminTest.live });
    }
    return undefined;
  });
  adminTest.calls = calls;
}

export function resetAdminTest() {
  adminTest.live = fixture();
  adminTest.providers = structuredClone(providerCatalog) as unknown as Record<ServiceName, ProviderOption[]>;
  adminTest.applies = false;
  adminTest.registry.mockReset();
  adminTest.registry.mockResolvedValue({ ok: true, message: null });
  serveSettings();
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
