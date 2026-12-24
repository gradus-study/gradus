// MIT-licensed project file (not derived from DeepTutor sources).
import React from "react";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import type {
  Catalog,
  SettingsContextValue,
} from "@/features/settings/store/SettingsStore";
import { AdminProvidersWorkspace } from "@/components/settings/admin/AdminProvidersWorkspace";
import { AdminModelsWorkspace } from "@/components/settings/admin/AdminModelsWorkspace";
import ModelSelector from "@/components/chat/home/ModelSelector";
import {
  orderProviderChoices,
  providerChoiceAutoServices,
} from "@/features/settings/admin/provider-admin";
import type { LLMOption } from "@/lib/llm-options";
import {
  reconcileRegistrySave,
  type RegistryEdit,
} from "@/lib/provider-registry";
import type { CatalogProfile } from "@/lib/model-catalog-types";

const mocks = vi.hoisted(() => ({
  settings: {} as SettingsContextValue,
  save: vi.fn(),
}));

vi.mock("@/features/settings/store/SettingsStore", () => ({
  useSettings: () => mocks.settings,
}));
vi.mock("@/lib/api", () => ({
  apiFetch: vi.fn(),
  apiUrl: (url: string) => url,
}));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (s: string, args?: Record<string, unknown>) =>
      s.replace(/{{(\w+)}}/g, (_, name) => String(args?.[name] ?? name)),
    i18n: { resolvedLanguage: "en", language: "en" },
  }),
}));
vi.mock("@/features/knowledge/api/engines", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  getEmbeddingUsage: () => Promise.resolve([]),
}));

function fixture(): Catalog {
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

const providerCatalog = {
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

let live: Catalog;
function showSettings(overrides: Record<string, unknown> = {}) {
  mocks.settings = {
    catalog: live,
    catalogEditable: true,
    providers: providerCatalog,
    connectionTargets: [],
    modelTests: {},
    testRunning: null,
    taskKinds: [],
    saveRegistry: mocks.save,
    saveRegistryWithStatus: mocks.save,
    runDetailedTest: vi.fn(),
    ...overrides,
  } as unknown as SettingsContextValue;
}

/**
 * Stand in for the settings store: apply the edit to the live catalog the way
 * the backend does, then publish the saved catalog directly.
 */
function saveThroughStore() {
  mocks.save.mockImplementation(async (edit: RegistryEdit) => {
    const saved = structuredClone(mocks.settings.catalog);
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
      mocks.settings.catalog,
      mocks.settings.catalog,
      saved,
      edit,
    );
    mocks.settings = { ...mocks.settings, catalog: nextCatalog };
    return { ok: true, message: null };
  });
}

beforeEach(() => {
  live = fixture();
  mocks.save.mockReset();
  mocks.save.mockResolvedValue({ ok: true, message: null });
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
});

it("pins the common providers at the head in the approved order", () => {
  expect(
    orderProviderChoices([
      { value: "openai", label: "OpenAI" },
      { value: "custom", label: "Custom" },
      { value: "openrouter", label: "OpenRouter" },
      { value: "aliyun", label: "Alibaba Cloud" },
      { value: "deepseek", label: "DeepSeek" },
      { value: "dashscope", label: "DashScope" },
    ]).map((choice) => choice.value),
  ).toEqual([
    "deepseek",
    "dashscope",
    "aliyun",
    "openrouter",
    "custom",
    "openai",
  ]);
});

it("starts a custom connection automatic on language models only", () => {
  expect(
    providerChoiceAutoServices({
      value: "custom",
      services: ["llm", "embedding", "tts", "stt"],
    }),
  ).toEqual(["llm"]);
  expect(
    providerChoiceAutoServices({
      value: "openai",
      services: ["llm", "embedding", "tts"],
    }),
  ).toEqual(["llm", "embedding", "tts"]);
});

it("adds a provider through a two-step dialog and saves the connection once", async () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: "Add provider" }));
  const dialog = screen.getByRole("dialog");
  expect(
    within(dialog).getByRole("heading", { name: "Add provider" }),
  ).toBeTruthy();
  // A single dialog with a single-column list, not a page of vendor cards.
  expect(within(dialog).getAllByRole("listitem")).toHaveLength(2);
  expect(within(dialog).queryByLabelText("Address")).toBeNull();

  // The common vendors sit at the head, in the approved order.
  expect(
    within(dialog)
      .getAllByRole("button")
      .filter((button) => button.textContent === "DeepSeek" || button.textContent === "Custom")
      .map((button) => button.textContent),
  ).toEqual(["DeepSeek", "Custom"]);

  fireEvent.click(within(dialog).getByRole("button", { name: "DeepSeek" }));
  expect(within(dialog).getByLabelText("Address")).toBeTruthy();
  expect(within(dialog).getByLabelText("API key")).toBeTruthy();
  fireEvent.change(within(dialog).getByLabelText("Address"), {
    target: { value: "https://api.deepseek.com/v1" },
  });
  fireEvent.change(within(dialog).getByLabelText("API key"), {
    target: { value: "sk-test" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1));
  expect(mocks.save).toHaveBeenCalledWith({
    kind: "provider",
    ref: { connection_id: expect.stringMatching(/^conn-/) },
    fields: {
      name: "DeepSeek",
      provider: "deepseek",
      base_url: "https://api.deepseek.com/v1",
      api_key: "sk-test",
      api_format: "auto",
      source_service: "llm",
    },
  });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("keeps the advanced panel collapsed and saves service overrides immediately including restore auto", async () => {
  saveThroughStore();
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: /^DeepSeek/ }));
  const summary = screen.getByText("Advanced");
  const details = summary.closest("details") as HTMLDetailsElement;
  expect(details.open).toBe(false);

  fireEvent.click(summary);
  expect(details.open).toBe(true);
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Apply changes" })).toBeNull();

  const services = screen.getByRole("group", { name: "Service type" });
  expect(
    within(services).getByRole("button", { name: "Language models" }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(
    within(services).getByRole("button", { name: "Embedding models" }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(
    within(services).getByRole("button", { name: "Text-to-Speech" }),
  ).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByText("Detected from built-in adapters")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Restore auto" })).toBeNull();

  fireEvent.click(
    within(services).getByRole("button", { name: "Text-to-Speech" }),
  );
  await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1));
  await waitFor(() =>
    expect(
      within(services).getByRole("button", { name: "Text-to-Speech" }),
    ).toHaveAttribute("aria-pressed", "true"),
  );
  expect(screen.getByText(/Manually configured/)).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Restore auto" }));
  await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(2));
  await waitFor(() =>
    expect(screen.getByText("Detected from built-in adapters")).toBeTruthy(),
  );
  expect(screen.queryByRole("button", { name: "Restore auto" })).toBeNull();
  expect(
    within(services).getByRole("button", { name: "Text-to-Speech" }),
  ).toHaveAttribute("aria-pressed", "false");
});

it("preselects adapter services in the add dialog and defaults custom to automatic", () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: "Add provider" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "DeepSeek" }));

  const summary = within(dialog).getByText("Advanced");
  const details = summary.closest("details") as HTMLDetailsElement;
  expect(details.open).toBe(false);
  fireEvent.click(summary);

  const services = within(dialog).getByRole("group", { name: "Service type" });
  expect(
    within(services).getByRole("button", { name: "Language models" }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(
    within(services).getByRole("button", { name: "Embedding models" }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(
    within(services).getByRole("button", { name: "Text-to-Speech" }),
  ).toHaveAttribute("aria-pressed", "false");
  expect(within(dialog).getByText("Detected from built-in adapters")).toBeTruthy();

  fireEvent.click(within(dialog).getByRole("button", { name: "Back" }));
  fireEvent.click(within(dialog).getByRole("button", { name: "Custom" }));
  fireEvent.click(within(dialog).getByText("Advanced"));
  expect(within(dialog).getByText("Detected from built-in adapters")).toBeTruthy();
  expect(
    within(dialog).queryByRole("button", { name: "Restore auto" }),
  ).toBeNull();
});

it("saves manual protocol and service overrides with a new provider", async () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: "Add provider" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "DeepSeek" }));
  fireEvent.change(within(dialog).getByLabelText("Address"), {
    target: { value: "https://api.deepseek.com/v1" },
  });
  fireEvent.change(within(dialog).getByLabelText("API key"), {
    target: { value: "sk-test" },
  });

  fireEvent.click(within(dialog).getByText("Advanced"));
  fireEvent.change(within(dialog).getByLabelText("Interface protocol"), {
    target: { value: "openai_chat" },
  });
  const services = within(dialog).getByRole("group", { name: "Service type" });
  fireEvent.click(
    within(services).getByRole("button", { name: "Text-to-Speech" }),
  );
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1));
  expect(mocks.save).toHaveBeenCalledWith({
    kind: "provider",
    ref: { connection_id: expect.stringMatching(/^conn-/) },
    fields: {
      name: "DeepSeek",
      provider: "deepseek",
      base_url: "https://api.deepseek.com/v1",
      api_key: "sk-test",
      api_format: "openai_chat",
      source_service: "llm",
      service_overrides: {
        llm: { enabled: true, binding: "deepseek" },
        embedding: { enabled: true, binding: "deepseek" },
        tts: { enabled: true, binding: "custom" },
        stt: { enabled: false, binding: "custom" },
        search: { enabled: false, binding: "deepseek" },
      },
    },
  });
});

it("keeps the add-provider dialog open and explains a refused save", async () => {
  mocks.save.mockResolvedValue({ ok: false, message: "Key rejected" });
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: "Add provider" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "DeepSeek" }));
  fireEvent.change(within(dialog).getByLabelText("API key"), {
    target: { value: "sk-wrong" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  expect(await screen.findByRole("alert")).toHaveTextContent("Key rejected");
  expect(screen.getByRole("dialog")).toBeTruthy();
});

it("edits a provider field with inline Apply and restores server value on Cancel", async () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: /^DeepSeek/ }));
  const address = screen.getByLabelText("Address") as HTMLInputElement;
  expect(address.placeholder).toBe("https://api.deepseek.com");
  expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
  fireEvent.change(address, {
    target: { value: "https://api.deepseek.com/v1" },
  });
  fireEvent.blur(address);
  expect(mocks.save).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Apply" }));
  await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1));
  expect(mocks.save).toHaveBeenCalledWith({
    kind: "provider",
    ref: { connection_id: "c1" },
    fields: {
      base_url: "https://api.deepseek.com/v1",
      discovery: null,
    },
  });

  fireEvent.change(screen.getByLabelText("Address"), {
    target: { value: "https://discarded.test/v1" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect((screen.getByLabelText("Address") as HTMLInputElement).value).toBe("");
  expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
  expect(mocks.save).toHaveBeenCalledTimes(1);
});

it("never renders a stored key, and only asks for a replacement on request", () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  expect(screen.getAllByText(/Key set/).length).toBeGreaterThan(0);
  fireEvent.click(screen.getByRole("button", { name: /^DeepSeek/ }));
  expect(screen.queryByDisplayValue("***")).toBeNull();
  expect(screen.queryByText("***")).toBeNull();
  expect(screen.queryByLabelText("API key")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Replace key" }));
  const input = screen.getByLabelText("API key") as HTMLInputElement;
  expect(input.type).toBe("password");
  expect(input.value).toBe("");
  // Merely opening the replacement field must not show an active Apply button:
  // that would silently erase the key that is already stored.
  expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
});

it("locks the saved name of a custom provider", async () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: /^Custom gateway/ }));
  const name = screen.getByLabelText("Name") as HTMLInputElement;
  expect(name).toHaveValue("Custom gateway");
  expect(name).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Address"), {
    target: { value: "https://gateway.test/v2" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Apply" }));
  await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1));
  expect(mocks.save.mock.calls[0][0].fields).toEqual({
    base_url: "https://gateway.test/v2",
    discovery: null,
  });
});

it("blocks deleting a provider that still owns models and says why", () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: /More · DeepSeek/ }));
  const remove = screen.getByRole("menuitem", { name: "Delete" });
  expect(remove).toBeDisabled();
  expect(screen.getByText("In use by 2 models")).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: /More · Custom gateway/ }));
  const customMenu = screen.getByRole("menu", {
    name: "More · Custom gateway",
  });
  expect(
    within(customMenu).getByRole("menuitem", { name: "Delete" }),
  ).not.toBeDisabled();
});

it("deletes an unused provider after confirmation", async () => {
  showSettings();
  render(<AdminProvidersWorkspace />);

  fireEvent.click(screen.getByRole("button", { name: /More · Custom gateway/ }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Delete" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1));
  expect(mocks.save).toHaveBeenCalledWith({
    kind: "provider",
    ref: { connection_id: "c2" },
    delete: true,
  });
});

it("shows one table per model type, with no enable column", () => {
  showSettings();
  render(<AdminModelsWorkspace initialTab="llm" />);

  const tabs = screen.getAllByRole("tab");
  expect(tabs.map((tab) => tab.textContent)).toEqual([
    "Language",
    "Embedding",
    "Voice",
  ]);
  expect(tabs[0]).toHaveAttribute("aria-selected", "true");
  expect(screen.getByText("DS Flash")).toBeTruthy();
  const languageTable = screen.getByRole("table");
  expect(within(languageTable).queryByText("Embedding")).toBeNull();
  expect(
    within(languageTable).queryByText("text-embedding-3-small"),
  ).toBeNull();
  expect(
    screen.queryByRole("columnheader", { name: /enable/i }),
  ).toBeNull();
  expect(screen.getByText("deepseek-flash")).toBeTruthy();
  expect(screen.getByText("DeepSeek")).toBeTruthy();

  fireEvent.click(screen.getByRole("tab", { name: "Embedding" }));
  expect(screen.queryByText("DS Flash")).toBeNull();
  expect(screen.getByText("text-embedding-3-small")).toBeTruthy();

  // Context and capability fields exist only for language models, so the
  // embedding row's menu must not offer routes into a panel that omits them.
  fireEvent.click(screen.getByRole("button", { name: "More · Embedding" }));
  const embeddingMenu = screen.getByRole("menu", {
    name: "More · Embedding",
  });
  expect(
    within(embeddingMenu).queryByRole("menuitem", {
      name: "Context length (tokens)",
    }),
  ).toBeNull();
  expect(
    within(embeddingMenu).getByRole("menuitem", { name: "Test connection" }),
  ).toBeTruthy();
});

it("renders the row more menu outside the table's clipping container", () => {
  showSettings();
  render(<AdminModelsWorkspace initialTab="llm" />);

  fireEvent.click(screen.getByRole("button", { name: /More · DS Flash/ }));
  const menu = screen.getByRole("menu", { name: /More · DS Flash/ });

  // The table wrapper owns overflow-x-auto for narrow screens. A menu inside
  // it would be cut off at the card edge, so the menu lives on document.body.
  expect(menu.closest("table")).toBeNull();
  expect(menu.closest(".overflow-x-auto")).toBeNull();
  expect(menu.parentElement).toBe(document.body);
  expect(
    within(menu).getByRole("menuitem", { name: "Context length (tokens)" }),
  ).toBeTruthy();
});

it("adds a model by provider, listed ID and display name", async () => {
  showSettings();
  render(<AdminModelsWorkspace initialTab="llm" />);

  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Configured provider"), {
    target: { value: "connection:c1" },
  });
  expect(within(dialog).getByLabelText("Model ID")).toHaveValue(
    "deepseek-chat",
  );
  expect(within(dialog).getByLabelText("Display name")).toHaveValue(
    "deepseek-chat",
  );
  fireEvent.change(within(dialog).getByLabelText("Display name"), {
    target: { value: "DeepSeek Flash" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1));
  const edit = mocks.save.mock.calls[0][0];
  expect(edit.kind).toBe("model");
  expect(edit.service).toBe("llm");
  expect(edit.profile_id).toMatch(/^llm-profile-/);
  expect(edit.model).toMatchObject({
    model: "deepseek-chat",
    name: "DeepSeek Flash",
    provider_ref: { connection_id: "c1", binding: "deepseek" },
  });
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});

it("lists a newly added model without a page reload", async () => {
  saveThroughStore();
  showSettings();
  render(<AdminModelsWorkspace initialTab="llm" />);

  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Configured provider"), {
    target: { value: "connection:c1" },
  });
  fireEvent.change(within(dialog).getByLabelText("Display name"), {
    target: { value: "DeepSeek Flash" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByText("DeepSeek Flash")).toBeTruthy();
  expect(screen.getByText("deepseek-chat")).toBeTruthy();
});

it("reflects set-default and delete for a newly added model immediately", async () => {
  saveThroughStore();
  showSettings();
  render(<AdminModelsWorkspace initialTab="llm" />);

  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Configured provider"), {
    target: { value: "connection:c1" },
  });
  fireEvent.change(within(dialog).getByLabelText("Display name"), {
    target: { value: "DeepSeek Flash" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  await screen.findByText("DeepSeek Flash");
  const addedRow = () =>
    screen.getByText("DeepSeek Flash").closest("tr") as HTMLElement;
  fireEvent.click(
    within(addedRow()).getByRole("button", {
      name: "Set as default",
    }),
  );
  await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(2));
  await waitFor(() =>
    expect(
      within(addedRow()).getByRole("button", {
        name: "Default model",
      }),
    ).toHaveAttribute("aria-pressed", "true"),
  );

  fireEvent.click(
    within(addedRow()).getByRole("button", {
      name: "More · DeepSeek Flash",
    }),
  );
  const menu = screen.getByRole("menu", { name: "More · DeepSeek Flash" });
  fireEvent.click(within(menu).getByRole("menuitem", { name: "Delete" }));
  await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(3));
  await waitFor(() => expect(screen.queryByText("DeepSeek Flash")).toBeNull());
});

it("lists a newly added embedding model without a page reload", async () => {
  saveThroughStore();
  showSettings();
  render(<AdminModelsWorkspace initialTab="embedding" />);

  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Configured provider"), {
    target: { value: "connection:c1" },
  });
  fireEvent.change(within(dialog).getByLabelText("Display name"), {
    target: { value: "Second embedding" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByText("Second embedding")).toBeTruthy();
});

it("lists a newly added voice model without a page reload", async () => {
  saveThroughStore();
  showSettings({
    providers: {
      ...providerCatalog,
      tts: [
        {
          value: "deepseek",
          label: "DeepSeek",
          base_url: "https://api.deepseek.com",
          default_model: "tts-1",
        },
      ],
    },
  });
  render(<AdminModelsWorkspace initialTab="voice" />);

  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const dialog = screen.getByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("Configured provider"), {
    target: { value: "connection:c1" },
  });
  fireEvent.change(within(dialog).getByLabelText("Display name"), {
    target: { value: "Voice one" },
  });
  fireEvent.click(within(dialog).getByRole("button", { name: "Finish" }));

  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(screen.getByText("Voice one")).toBeTruthy();
});

it("opens a row from its more menu and sets it as the default", async () => {
  live.services.llm.active_model_id = null;
  showSettings();
  render(<AdminModelsWorkspace initialTab="llm" />);

  fireEvent.click(screen.getByRole("button", { name: /More · DS Flash/ }));
  fireEvent.click(
    screen.getByRole("menuitem", { name: "Context length (tokens)" }),
  );
  const context = screen.getByRole("spinbutton") as HTMLInputElement;
  await waitFor(() => expect(document.activeElement).toBe(context));

  fireEvent.click(screen.getByRole("button", { name: "Set as default" }));
  await waitFor(() => expect(mocks.save).toHaveBeenCalledTimes(1));
  expect(mocks.save).toHaveBeenCalledWith({
    kind: "default",
    service: "llm",
    profile_id: "llm-profile",
    model_id: "ds-flash",
  });
});

it("marks models by their own vendor and keeps the full display name", () => {
  const options: LLMOption[] = [
    {
      profile_id: "p1",
      model_id: "m1",
      profile_name: "DeepSeek account",
      model_name: "DeepSeek-Flash",
      model: "deepseek-flash",
      provider: "openai",
      provider_label: "Shared gateway",
      is_active_default: true,
    },
    {
      profile_id: "p2",
      model_id: "m2",
      profile_name: "Gemini account",
      model_name: "Gemini-Flash",
      model: "gemini-flash",
      provider: "openai",
      provider_label: "Shared gateway",
      is_active_default: false,
    },
    {
      profile_id: "p3",
      model_id: "m3",
      profile_name: "Mystery account",
      model_name: "Mystery",
      model: "custom-model-1",
      provider: "openai",
      provider_label: "Shared gateway",
      is_active_default: false,
    },
  ];
  render(
    <ModelSelector
      options={options}
      activeDefault={{ profile_id: "p1", model_id: "m1" }}
      value={null}
      loading={false}
      error={false}
      onChange={() => {}}
    />,
  );

  const trigger = screen.getByRole("button", {
    name: "Select model: DeepSeek-Flash",
  });
  expect(trigger.querySelector("[data-provider-mark]")).toBeNull();
  expect(
    trigger.querySelector("img")?.getAttribute("src"),
  ).toBe("/provider-icons/deepseek-color.svg");

  fireEvent.click(trigger);
  const rows = screen.getAllByRole("button", { name: /-Flash \|/ });
  expect(rows.map((row) => row.getAttribute("aria-label"))).toEqual([
    "DeepSeek-Flash | DeepSeek account",
    "Gemini-Flash | Gemini account",
  ]);
  expect(
    rows.map((row) => row.querySelector("img")?.getAttribute("src")),
  ).toEqual([
    "/provider-icons/deepseek-color.svg",
    "/provider-icons/gemini-color.svg",
  ]);
  expect(
    rows.every((row) => row.querySelector("[data-provider-mark]") === null),
  ).toBe(true);

  const fallbackRow = screen.getByRole("button", {
    name: "Mystery | Mystery account",
  });
  expect(fallbackRow.querySelector("img")).toBeNull();
  expect(
    fallbackRow.querySelector("svg")?.getAttribute("aria-hidden"),
  ).toBe("true");
});
