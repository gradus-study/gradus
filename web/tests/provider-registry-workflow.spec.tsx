// Modified by the Gradus project, 2026.
import React, { useEffect } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  within,
  waitFor,
} from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import {
  SettingsProvider,
  useSettings,
  type Catalog,
  type CatalogModel,
  type CatalogProfile,
  type ServiceName,
  type SettingsContextValue,
} from "@/features/settings/store/SettingsStore";
import { ModelsWorkspace } from "@/components/settings/ModelsWorkspace";
import { RegistryProbe } from "@/components/settings/RegistryControls";
import {
  flattenModels,
  providerRegistry,
  providerProbeInput,
  reconcileRegistrySave,
  providerServiceSupport,
  updateProvider,
} from "@/lib/provider-registry";
import { AddProviderPanel } from "@/components/settings/AddProviderPanel";
import { modelTestFingerprint } from "@/lib/model-settings";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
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
const xai = () => ({
  id: "x",
  name: "xAI",
  provider: "xai",
  api_key: "***",
  base_url: "https://api.x.ai/v1",
  api_version: "",
});

let live: Catalog;
let settingsState: SettingsContextValue;
let providerOverrides: Partial<SettingsContextValue["providers"]> = {};
let calls: RecordedFetch[] = [];
let fetchSpy!: ReturnType<typeof stubFetch>["fetchSpy"];
let probeHandler:
  | ((req: RecordedFetch) => Response | Promise<Response>)
  | null = null;

function HarnessBody({
  page,
}: {
  page: "llm" | "embedding" | "search" | "voice";
}) {
  const value = useSettings();
  useEffect(() => {
    settingsState = value;
  }, [value]);
  if (value.settingsLoading) return null;
  return <ModelsWorkspace page={page} />;
}

function Harness({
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

async function mountHarness(
  page: "llm" | "embedding" | "search" | "voice",
  providerOptions?: Partial<SettingsContextValue["providers"]>,
) {
  providerOverrides = providerOptions ?? {};
  const view = render(<Harness page={page} />);
  await waitFor(() => expect(settingsState?.settingsLoading).toBe(false));
  return view;
}

const registrySaves = () =>
  calls.filter(
    (c) => c.pathname === "/api/settings/apply/registry" && c.method === "POST",
  );

beforeEach(() => {
  live = fixture();
  providerOverrides = {};
  probeHandler = null;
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
        catalog: structuredClone(live),
        providers: {
          llm: [{ value: "custom", label: "Custom", base_url: "" }],
          task: [],
          embedding: [],
          search: [{ value: "tavily", label: "Tavily", requires_api_key: true }],
          tts: [],
          stt: [],
          ...providerOverrides,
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
        const bucket = live.services[edit.service];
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
      return jsonResponse({ catalog: structuredClone(live) });
    }
    if (req.pathname === "/api/knowledge-bases/embedding-usage") {
      return jsonResponse({ knowledge_bases: [] });
    }
    if (req.pathname === "/api/settings/search-usage") {
      return jsonResponse({ providers: [] });
    }
    if (req.pathname === "/api/settings/test-provider" && req.method === "POST") {
      if (probeHandler) return probeHandler(req);
      return jsonResponse({ status: "connected", models: [] });
    }
    return undefined;
  });
  calls = stub.calls;
  fetchSpy = stub.fetchSpy;
});

it("projects old accounts and models without rewriting stored data or combining accounts", () => {
  const before = structuredClone(live);
  expect(providerRegistry(live).map((p) => p.id)).toEqual([
    "llm:legacy",
    "search:search",
  ]);
  expect(flattenModels(live, ["llm"]).map((r) => r.model?.id)).toEqual([
    "one",
    "two",
  ]);
  expect(live).toEqual(before);
});

it("keeps a flat model list, shows the selected identity, and never exposes credentials in model pages", async () => {
  await mountHarness("llm");
  fireEvent.click(screen.getByRole("button", { name: /My account.*Two/ }));
  const editor = screen.getByRole("region", { name: "Model settings" });
  expect(within(editor).getByRole("heading", { name: "Two" })).toBeTruthy();
  expect(within(editor).getByLabelText("Model ID")).toHaveValue("model-two");
  expect(within(editor).getByLabelText("Context length (tokens)")).toHaveValue(
    128000,
  );
  expect(screen.queryByLabelText("API key")).toBeNull();
  expect(screen.queryByLabelText("Provider URL")).toBeNull();
  expect(settingsState.catalog.services.llm.active_model_id).toBe("one");
  fireEvent.click(within(editor).getByRole("button", { name: "Rename model" }));
  fireEvent.change(
    within(editor).getByRole("textbox", { name: "Rename model" }),
    { target: { value: "My reasoning model" } },
  );
  fireEvent.click(within(editor).getByRole("button", { name: "Apply" }));
  await waitFor(() =>
    expect(
      within(editor).getByRole("heading", { name: "My reasoning model" }),
    ).toBeTruthy(),
  );
  expect(settingsState.catalog.services.llm.profiles[0].models[1].id).toBe(
    "two",
  );
});

it("requires a model ID before creating the row and saves it directly on Continue", async () => {
  await mountHarness("llm");
  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  fireEvent.change(screen.getByLabelText("Configured provider"), {
    target: { value: "llm:legacy" },
  });
  const continueButton = screen.getByRole("button", { name: "Continue" });
  expect(continueButton).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Model ID"), {
    target: { value: "custom/model-id" },
  });
  expect(continueButton).not.toBeDisabled();
  fireEvent.click(continueButton);
  await waitFor(() => expect(registrySaves()).toHaveLength(1));
  const editor = await screen.findByRole("region", { name: "Model settings" });
  expect(
    within(editor).getByRole("heading", { name: "custom/model-id" }),
  ).toBeTruthy();
  expect(within(editor).queryByRole("button", { name: "Save model" })).toBeNull();
  const added = settingsState.catalog.services.llm.profiles
    .flatMap((p) => p.models)
    .find((m) => m.model === "custom/model-id");
  expect(added).toMatchObject({
    model: "custom/model-id",
    name: "custom/model-id",
    provider_ref: expect.objectContaining({ profile_id: "legacy" }),
  });
});

it("prefills the add panel with the provider's default model", async () => {
  await mountHarness("llm", {
    llm: [{ value: "custom", label: "Custom", base_url: "", default_model: "auto-model" }],
  });
  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  fireEvent.change(screen.getByLabelText("Configured provider"), {
    target: { value: "llm:legacy" },
  });
  expect(screen.getByLabelText("Model ID")).toHaveValue("auto-model");
  expect(screen.getByRole("button", { name: "Continue" })).not.toBeDisabled();
});

it("restores the add panel from the URL so a refresh shows the same surface", async () => {
  window.history.replaceState(
    null,
    "",
    "/settings/llm?add=1&provider=llm%3Alegacy",
  );
  await mountHarness("llm");
  expect(screen.getByRole("region", { name: "Add model" })).toBeTruthy();
  expect(screen.getByLabelText("Configured provider")).toHaveValue("llm:legacy");
});

it("opens exactly the model named by profile and model query parameters", async () => {
  window.history.replaceState(
    null,
    "",
    "/settings/llm?profile=legacy&model=two",
  );
  await mountHarness("llm");
  const editor = screen.getByRole("region", { name: "Model settings" });
  expect(within(editor).getByRole("heading", { name: "Two" })).toBeTruthy();
  expect(within(editor).getByLabelText("Model ID")).toHaveValue("model-two");
});

it("rejects a blank model ID on inline Apply without saving", async () => {
  window.history.replaceState(
    null,
    "",
    "/settings/llm?profile=legacy&model=two",
  );
  await mountHarness("llm");
  const editor = screen.getByRole("region", { name: "Model settings" });
  fireEvent.change(within(editor).getByLabelText("Model ID"), {
    target: { value: "" },
  });
  fireEvent.click(within(editor).getByRole("button", { name: "Apply" }));
  expect(within(editor).getByRole("alert").textContent).toBe(
    "Model ID is required.",
  );
  expect(registrySaves()).toHaveLength(0);
});

it("search is a flat engine configuration without a fake context or model ID", async () => {
  await mountHarness("search");
  fireEvent.click(
    screen.getByRole("button", { name: /Search account.*Search account/ }),
  );
  expect(screen.getByLabelText("Maximum results")).toHaveValue(5);
  expect(screen.queryByLabelText("Model ID")).toBeNull();
  expect(screen.queryByLabelText("Context length (tokens)")).toBeNull();
});

it("only offers search engines with a supported adapter", async () => {
  live.connections = [xai()];
  await mountHarness("search");
  fireEvent.click(screen.getByRole("button", { name: "Add search configuration" }));
  const select = screen.getByLabelText("Configured provider");
  expect(within(select).queryByRole("option", { name: "xAI" })).toBeNull();
  expect(within(select).getByRole("option", { name: "Search account" })).toBeTruthy();
});

it("offers unverified embedding providers after opting into custom integration", async () => {
  live.connections = [xai()];
  await mountHarness("embedding");
  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const select = screen.getByLabelText("Configured provider");
  expect(within(select).queryByRole("option", { name: "xAI" })).toBeNull();
  fireEvent.click(screen.getByLabelText("Show other providers for custom integration"));
  expect(within(select).getByRole("option", { name: "xAI" })).toBeTruthy();
  fireEvent.change(select, { target: { value: "connection:x" } });
  fireEvent.change(screen.getByLabelText("Model ID"), {
    target: { value: "text-embedding-3-small" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  await waitFor(() => expect(registrySaves()).toHaveLength(1));
  expect(
    await screen.findByRole("region", { name: "Model connection test" }),
  ).toBeTruthy();
  const profile = settingsState.catalog.services.embedding.profiles.at(-1)!;
  // `custom` is the OpenAI-compatible binding, whose embedding endpoint the
  // backend derives from the connection URL.
  expect(profile.models[0].provider_ref).toMatchObject({
    connection_id: "x",
    binding: "custom",
  });
  // Let the editor's usage fetch land so its state update stays in this test.
  await waitFor(() => expect(screen.queryByText("Loading...")).toBeNull());
});

it("invalidates tests on referenced key changes but keeps them after unrelated model edits", () => {
  const model = live.services.llm.profiles[0].models[0];
  model.provider_ref = {
    service: "search",
    profile_id: "search",
    binding: "custom",
  };
  const before = modelTestFingerprint(live, "llm", "legacy", "one");
  live.services.llm.profiles[0].models[1].model = "changed-sibling";
  expect(modelTestFingerprint(live, "llm", "legacy", "one")).toBe(before);
  live.services.search.profiles[0].api_key = "rotated";
  expect(modelTestFingerprint(live, "llm", "legacy", "one")).not.toBe(before);
});

it("reconciles a single model save without overwriting sibling or later typing", () => {
  const submitted = structuredClone(live),
    current = structuredClone(live),
    saved = structuredClone(live);
  current.services.llm.profiles[0].models[1].model = "unsaved-sibling";
  saved.services.llm.profiles[0].models[0].name = "Saved name";
  const edit = {
    kind: "model" as const,
    service: "llm" as const,
    profile_id: "legacy",
    model: submitted.services.llm.profiles[0].models[0],
  };
  const next = reconcileRegistrySave(current, submitted, saved, edit);
  expect(next.services.llm.profiles[0].models[1].model).toBe("unsaved-sibling");
  expect(next.services.llm.profiles[0].models[0].name).toBe("Saved name");
  current.services.llm.profiles[0].models[0].name = "Typed during save";
  expect(
    reconcileRegistrySave(current, submitted, saved, edit).services.llm
      .profiles[0].models[0].name,
  ).toBe("Typed during save");
});

it("adopts a profile created by a newly added model so the row appears immediately", () => {
  const submitted = structuredClone(live);
  const current = structuredClone(live);
  const saved = structuredClone(live);
  const profile = {
    id: "added-profile",
    name: "Added provider",
    binding: "custom",
    provider_ref: { connection_id: "added-connection" },
    models: [
      {
        id: "added-model",
        name: "Added model",
        model: "added-model",
        provider_ref: { connection_id: "added-connection" },
      },
    ],
  } as unknown as (typeof saved)["services"]["llm"]["profiles"][number];
  saved.services.llm.profiles.push(profile);

  const next = reconcileRegistrySave(current, submitted, saved, {
    kind: "model",
    service: "llm",
    profile_id: profile.id,
    model: profile.models[0],
  });

  expect(next.services.llm.profiles.at(-1)).toEqual(profile);
  expect(current.services.llm.profiles).toHaveLength(
    submitted.services.llm.profiles.length,
  );
});

it("discards an in-flight discovery after switching provider credentials", async () => {
  let finish!: (v: Response) => void;
  probeHandler = () =>
    new Promise<Response>((resolve) => {
      finish = resolve;
    });
  const onResult = vi.fn();
  const view = render(
    <RegistryProbe
      input={{
        binding: "custom",
        base_url: "https://old.test",
        api_key: "old",
      }}
      onResult={onResult}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Test provider" }));
  view.rerender(
    <RegistryProbe
      input={{
        binding: "custom",
        base_url: "https://new.test",
        api_key: "new",
      }}
      onResult={onResult}
    />,
  );
  finish(jsonResponse({ status: "connected", models: [{ id: "stale" }] }));
  await waitFor(() => {
    const call = fetchSpy.mock.calls.find(([url]) =>
      String(url).includes("/api/settings/test-provider"),
    );
    expect((call?.[1]?.signal as AbortSignal | undefined)?.aborted).toBe(true);
  });
  expect(onResult).not.toHaveBeenCalled();
});

it("sends the search proxy and explains JSON rejection from a Docker loopback address", async () => {
  const catalog = fixture();
  catalog.services.search.profiles = [{
    id: "search", name: "Local search", provider: "searxng",
    base_url: "http://localhost:8888", api_key: "", api_version: "",
    proxy: "http://proxy:3128", models: [],
  }];
  const source = providerRegistry(catalog).find((item) => item.provider === "searxng")!;
  probeHandler = () =>
    jsonResponse({ status: "json_forbidden", models: [], http_status: 403 });
  render(<RegistryProbe input={providerProbeInput(source)} onResult={() => {}} />);
  fireEvent.click(screen.getByRole("button", { name: "Test provider" }));
  await waitFor(() => expect(screen.getByRole("status").textContent).toContain("search.formats"));
  expect(screen.getByRole("status").textContent).toContain("HTTP 403");
  expect(screen.getByRole("status").textContent).toContain("Gradus container");
  const probeCall = calls.find((c) => c.pathname === "/api/settings/test-provider")!;
  expect((probeCall.json() as { proxy?: string }).proxy).toBe("http://proxy:3128");
});

it("shows an empty search result as a reachable API with an engine warning", () => {
  render(<RegistryProbe
    input={{ service: "search", binding: "searxng", base_url: "http://localhost:8888" }}
    discovery={{ status: "connected", models: [], warning: "empty_results" }}
    onResult={() => {}}
  />);
  expect(screen.getByRole("status").textContent).toContain("Provider connected");
  expect(screen.getByRole("status").textContent).toContain("enabled engines");
  expect(screen.getByRole("status").textContent).not.toContain("Gradus container");
});

it("only lists and creates voice model types", async () => {
  const included = ["tts", "stt"] as const;
  const excluded = [] as const;
  const first = "Text-to-Speech";
  const second = "Speech-to-Text";
  for (const service of included) {
    live.services[service].profiles = [{
      ...structuredClone(live.services.llm.profiles[0]),
      id: service,
      models: [{ id: service, model: `${service}-model`, name: `${service}-model` }],
    }];
  }
  await mountHarness("voice");
  for (const service of included) expect(screen.getAllByText(`${service}-model`).length).toBeGreaterThan(0);
  for (const service of excluded) expect(screen.queryByText(`${service}-model`)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  const select = screen.getByRole("combobox", { name: "Model type" });
  expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual([first, second]);
  expect((select as HTMLSelectElement).value).toBe(included[0]);
});

it("does not reinterpret old broad multimodal discovery as generation support", () => {
  render(<RegistryProbe
    input={{ binding: "custom", base_url: "https://example.test/v1", api_key: "", service: "llm" }}
    discovery={{ status: "connected", models: [], capabilities: [{ category: "multimodal", evidence: "metadata" }] }}
    onResult={() => {}}
  />);
  expect(screen.queryByText("Detected")).toBeNull();
  expect(screen.getByText("Voice")).toBeTruthy();
});

it("keeps explicit disabled services out of new model choices even in custom mode", async () => {
  live.services.llm.profiles[0].service_overrides = { tts: { enabled: false } };
  await mountHarness("voice");
  fireEvent.click(screen.getByRole("button", { name: "Add model" }));
  fireEvent.click(screen.getByLabelText("Show other providers for custom integration"));
  expect(within(screen.getByLabelText("Configured provider")).queryByRole("option", { name: "My account" })).toBeNull();
  expect(live.services.llm.profiles[0].models).toHaveLength(2);
});

it("uses live service metadata while manual choices survive reprobes and credential edits", () => {
  const source = providerRegistry(live)[0];
  source.source.discovery = { status: "connected", models: [], capabilities: [{ category: "tts", evidence: "metadata" }] };
  const providers = { llm: [], tts: [] } as unknown as SettingsContextValue["providers"];
  expect(providerServiceSupport(source, "tts", [], providers)).toEqual({ enabled: true, evidence: "detected" });
  updateProvider(live, source.ref, "service_overrides", { tts: { enabled: false }, stt: { enabled: true, binding: "custom" } });
  expect(source.source.discovery?.status).toBe("connected");
  expect(providerServiceSupport(source, "tts", [], providers)).toEqual({ enabled: false, evidence: "manual" });
  updateProvider(live, source.ref, "api_key", "rotated");
  expect(source.source.discovery).toBeUndefined();
  expect(providerServiceSupport(source, "stt", [], providers)).toEqual({ enabled: true, evidence: "manual" });
});

it("categorizes cross-service providers without duplicating accounts and supports search", () => {
  const props = {
    options: [
      { value: "a", label: "Aggregate", services: ["llm", "tts"] as const },
      { value: "b", label: "Search only", services: ["search"] as const },
      { value: "custom", label: "Custom", services: [] },
    ].map((p) => ({ ...p, services: [...p.services] })),
    vendor: "",
    onVendor: vi.fn(),
    onCreate: vi.fn(),
    onCancel: vi.fn(),
  };
  render(<AddProviderPanel {...props} />);
  fireEvent.click(screen.getByRole("button", { name: "Multiple services" }));
  expect(screen.getByRole("radio", { name: "Aggregate" })).toBeTruthy();
  expect(screen.queryByRole("radio", { name: "Search only" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "All" }));
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "Search only" } });
  expect(screen.getAllByRole("radio")).toHaveLength(1);
  expect(screen.getByRole("radio", { name: "Search only" })).toBeTruthy();
});

it("failed reprobes replace stale discovery instead of retaining a green capability result", async () => {
  probeHandler = () => Promise.reject(new Error("network"));
  const onResult = vi.fn();
  render(<RegistryProbe input={{ binding: "custom", base_url: "https://gateway.test/v1" }} discovery={{ status: "connected", models: [{ id: "old" }] }} onResult={onResult} />);
  fireEvent.click(screen.getByRole("button", { name: "Test provider" }));
  await waitFor(() => expect(onResult).toHaveBeenCalledWith(expect.objectContaining({ status: "unreachable", models: [] })));
  expect(screen.queryByText("Model list retrieved. Test a specific model to verify inference access.")).toBeNull();
});

it("preserves typed add model input when the catalog gains another model", async () => {
  window.history.replaceState(null, "", "/settings/llm?add=1&service=llm&provider=llm%3Alegacy");
  await mountHarness("llm");
  fireEvent.change(screen.getByLabelText("Model ID"), { target: { value: "custom-unsaved" } });
  live.services.llm.profiles[0].models.push({ id: "arrived", name: "Arrived", model: "arrived" });
  await act(async () => {
    await settingsState.reloadSettings();
  });
  expect((screen.getByLabelText("Model ID") as HTMLInputElement).value).toBe("custom-unsaved");
  expect(new URLSearchParams(window.location.search).get("model")).toBe("custom-unsaved");
});

it("restores a typed add model across a remount", async () => {
  window.history.replaceState(null, "", "/settings/llm?add=1&service=llm&provider=llm%3Alegacy&model=custom-unsaved");
  const view = await mountHarness("llm");
  await screen.findByRole("region", { name: "Add model" });
  expect((screen.getByLabelText("Model ID") as HTMLInputElement).value).toBe("custom-unsaved");
  fireEvent.change(screen.getByLabelText("Configured provider"), { target: { value: "" } });
  expect(new URLSearchParams(window.location.search).has("provider")).toBe(false);
  view.unmount();
  await mountHarness("llm");
  await screen.findByRole("region", { name: "Add model" });
  expect((screen.getByLabelText("Configured provider") as HTMLSelectElement).value).toBe("");
});

it("restores a model draft before a provider has been selected", async () => {
  window.history.replaceState(null, "", "/settings/llm?add=1&service=llm");
  const view = await mountHarness("llm");
  await screen.findByRole("region", { name: "Add model" });
  fireEvent.change(screen.getByLabelText("Model ID"), {
    target: { value: "custom-unsaved" },
  });
  expect(new URLSearchParams(window.location.search).get("model")).toBe("custom-unsaved");
  view.unmount();
  await mountHarness("llm");
  await screen.findByRole("region", { name: "Add model" });
  expect((screen.getByLabelText("Configured provider") as HTMLSelectElement).value).toBe("");
  expect((screen.getByLabelText("Model ID") as HTMLInputElement).value).toBe("custom-unsaved");
});
