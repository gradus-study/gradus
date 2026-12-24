// MIT-licensed project file (not derived from DeepTutor sources).
import React, { Profiler, useEffect } from "react";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { AppShellProvider } from "@/context/AppShellContext";
import { AdminModelsWorkspace } from "@/components/settings/admin/AdminModelsWorkspace";
import { AdminProvidersWorkspace } from "@/components/settings/admin/AdminProvidersWorkspace";
import { ModelsWorkspace } from "@/components/settings/ModelsWorkspace";
import { TaskModelsWorkspace } from "@/components/settings/TaskModelsWorkspace";
import AppearanceSettingsSection from "@/features/settings/sections/AppearanceSettingsSection";
import DocumentParsingSettingsSection from "@/features/settings/sections/DocumentParsingSettingsSection";
import GeneralSettingsSection from "@/features/settings/sections/GeneralSettingsSection";
import {
  SettingsProvider,
  defaultCatalog,
  useSettings,
  type Catalog,
} from "@/features/settings/store/SettingsStore";
import { UiSettingsProvider } from "@/features/settings/store/UiSettingsProvider";
import { invalidateLLMOptionsCache } from "@/lib/llm-options";

initI18n("en");

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/admin/llm",
}));

vi.mock("next/dynamic", () => ({
  default: () => () => <div data-testid="code-preview" />,
}));

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function requestUrl(input: RequestInfo | URL): string {
  const raw =
    typeof input === "string"
      ? input
      : input instanceof URL
        ? input.toString()
        : input.url;
  return new URL(raw, "http://localhost").pathname;
}

function makeCatalog(): Catalog {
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

const PROVIDERS = {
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

function SettingsCapture({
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

function createSelectRecorder(getSelect: () => HTMLSelectElement | null) {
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

beforeEach(() => {
  localStorage.clear();
  invalidateLLMOptionsCache();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("immediate select stability across admin and user settings", () => {
  it("keeps AdminModelsWorkspace dropdowns (reasoning effort, capabilities, send_dimensions) on new value for every render until server responds, and reverts on failure", async () => {
    let liveCatalog = makeCatalog();
    const pendingGates: Array<{
      gate: ReturnType<typeof deferred<void>>;
      fail?: boolean;
    }> = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input);
        if (url === "/api/auth/status") {
          return jsonResponse({ enabled: false, authenticated: true });
        }
        if (url === "/api/settings" || url === "/api/settings/ui") {
          return jsonResponse({
            catalog: liveCatalog,
            ui: {
              theme: "snow",
              language: "en",
              response_language: "en",
              authenticated: true,
              language_configured: true,
            },
            providers: PROVIDERS,
            connection_targets: [
              {
                id: "openai",
                label: "OpenAI",
                services: {
                  llm: { binding: "openai", enabled: true },
                  embedding: { binding: "openai", enabled: true },
                },
              },
            ],
          });
        }
        if (url === "/api/settings/apply/registry" && init?.method === "POST") {
          const entry = pendingGates.shift();
          if (entry) {
            await entry.gate.promise;
            if (entry.fail) {
              return jsonResponse({ detail: "Rejected by policy" }, 500);
            }
          }
          const edit = JSON.parse(String(init.body)) as {
            service: "llm" | "embedding";
            profile_id: string;
            model: Catalog["services"]["llm"]["profiles"][0]["models"][0];
          };
          liveCatalog = structuredClone(liveCatalog);
          const profile = liveCatalog.services[edit.service].profiles.find(
            (p) => p.id === edit.profile_id,
          )!;
          const idx = profile.models.findIndex((m) => m.id === edit.model.id);
          profile.models[idx] = edit.model;
          return jsonResponse({ catalog: liveCatalog });
        }
        if (url === "/api/knowledge/embedding-usage") {
          return jsonResponse([]);
        }
        return jsonResponse({});
      }),
    );

    let settingsRef: ReturnType<typeof useSettings> | null = null;
    let activeSelect: HTMLSelectElement | null = null;
    const recorder = createSelectRecorder(() => activeSelect);

    render(
      <AppShellProvider>
        <SettingsProvider>
          <SettingsCapture
            onValue={(s) => {
              settingsRef = s;
            }}
          />
          <Profiler id="admin-models" onRender={recorder.onRender}>
            <AdminModelsWorkspace initialTab="llm" />
          </Profiler>
        </SettingsProvider>
      </AppShellProvider>,
    );

    await waitFor(() => expect(settingsRef?.settingsLoading).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "GPT" }));

    // 1. Reasoning effort: delayed success must stay "high" on every render.
    const effortSelect = screen.getByLabelText(
      "Reasoning effort",
    ) as HTMLSelectElement;
    activeSelect = effortSelect;
    expect(effortSelect.value).toBe("");

    const effortSuccessGate = deferred<void>();
    pendingGates.push({ gate: effortSuccessGate });
    const startIdx1 = recorder.values.length;
    fireEvent.change(effortSelect, { target: { value: "high" } });

    expect(effortSelect.value).toBe("high");
    expect(recorder.values.slice(startIdx1).length).toBeGreaterThan(0);
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill("high"),
    );
    expect(recorder.disabledStates.slice(startIdx1).every((d) => !d)).toBe(true);

    await act(async () => {
      effortSuccessGate.resolve();
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(
        settingsRef?.catalog.services.llm.profiles[0].models[0].reasoning_effort,
      ).toBe("high"),
    );
    expect(effortSelect.value).toBe("high");
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill("high"),
    );

    // 2. Reasoning effort: delayed failure stays "low" while in-flight, then reverts to "high".
    const effortFailGate = deferred<void>();
    pendingGates.push({ gate: effortFailGate, fail: true });
    const startIdx2 = recorder.values.length;
    fireEvent.change(effortSelect, { target: { value: "low" } });

    expect(effortSelect.value).toBe("low");
    expect(recorder.values.slice(startIdx2)).toEqual(
      Array(recorder.values.slice(startIdx2).length).fill("low"),
    );

    await act(async () => {
      effortFailGate.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Rejected by policy/,
    );
    expect(effortSelect.value).toBe("high");

    // 3. Capability select with concurrent sibling update on same model.
    const capSelect = screen.getByLabelText(
      "Tool calling",
    ) as HTMLSelectElement;
    activeSelect = capSelect;
    expect(capSelect.value).toBe("auto");

    const nameGate = deferred<void>();
    const capGate = deferred<void>();
    pendingGates.push({ gate: nameGate }, { gate: capGate });

    fireEvent.change(screen.getByLabelText("Display name"), {
      target: { value: "GPT Renamed" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));

    const startIdx3 = recorder.values.length;
    fireEvent.change(capSelect, { target: { value: "true" } });
    expect(capSelect.value).toBe("true");

    // First write (name) finishes while capability write is still pending: capSelect must stay "true".
    await act(async () => {
      nameGate.resolve();
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(settingsRef?.catalog.services.llm.profiles[0].models[0].name).toBe(
        "GPT Renamed",
      ),
    );
    expect(capSelect.value).toBe("true");
    expect(recorder.values.slice(startIdx3)).toEqual(
      Array(recorder.values.slice(startIdx3).length).fill("true"),
    );

    await act(async () => {
      capGate.resolve();
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(
        settingsRef?.catalog.services.llm.profiles[0].models[0].capabilities
          ?.tools,
      ).toBe(true),
    );
    expect(recorder.values.slice(startIdx3)).toEqual(
      Array(recorder.values.slice(startIdx3).length).fill("true"),
    );

    // 4. Embedding Send dimensions select.
    fireEvent.click(screen.getByRole("tab", { name: "Embedding" }));
    fireEvent.click(screen.getByRole("button", { name: "Embed Small" }));
    const sendDimSelect = screen.getByLabelText(
      "Send dimensions in embedding requests",
    ) as HTMLSelectElement;
    activeSelect = sendDimSelect;
    expect(sendDimSelect.value).toBe("auto");

    const dimGate = deferred<void>();
    pendingGates.push({ gate: dimGate });
    const startIdx4 = recorder.values.length;
    fireEvent.change(sendDimSelect, { target: { value: "false" } });
    expect(sendDimSelect.value).toBe("false");

    await act(async () => {
      dimGate.resolve();
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(
        settingsRef?.catalog.services.embedding.profiles[0].models[0]
          .send_dimensions,
      ).toBe(false),
    );
    expect(recorder.values.slice(startIdx4)).toEqual(
      Array(recorder.values.slice(startIdx4).length).fill("false"),
    );

    const dimFailGate = deferred<void>();
    pendingGates.push({ gate: dimFailGate, fail: true });
    const startIdx5 = recorder.values.length;
    fireEvent.change(sendDimSelect, { target: { value: "true" } });
    expect(recorder.values.slice(startIdx5)).toEqual(
      Array(recorder.values.slice(startIdx5).length).fill("true"),
    );
    await act(async () => {
      dimFailGate.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Rejected by policy/,
    );
    expect(sendDimSelect.value).toBe("false");
  });

  it("keeps TaskModelsWorkspace selects on new value across all renders during delayed save and reverts on failure", async () => {
    let liveCatalog = makeCatalog();
    const gates: Array<{
      gate: ReturnType<typeof deferred<void>>;
      fail?: boolean;
    }> = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input);
        if (url === "/api/auth/status") {
          return jsonResponse({ enabled: false, authenticated: true });
        }
        if (url === "/api/settings" || url === "/api/settings/ui") {
          return jsonResponse({
            catalog: liveCatalog,
            ui: {
              theme: "snow",
              language: "en",
              response_language: "en",
              authenticated: true,
              language_configured: true,
            },
            task_kinds: [
              { id: "session_title", group: "chat", default: "global" },
            ],
            providers: PROVIDERS,
            connection_targets: [],
          });
        }
        if (url === "/api/settings/apply/registry" && init?.method === "POST") {
          const entry = gates.shift();
          if (entry) {
            await entry.gate.promise;
            if (entry.fail) {
              return jsonResponse({ detail: "Task save rejected" }, 500);
            }
          }
          const edit = JSON.parse(String(init.body)) as {
            task: {
              mode: string;
              selection?: { profile_id: string; model_id: string };
              task_kind?: string;
            };
          };
          liveCatalog = structuredClone(liveCatalog);
          if (edit.task.task_kind) {
            liveCatalog.services.task.overrides = {
              ...(liveCatalog.services.task.overrides ?? {}),
              [edit.task.task_kind]: {
                mode: edit.task.mode as "reference",
                selection: edit.task.selection,
              },
            };
          } else {
            liveCatalog.services.task.mode = edit.task.mode as "reference";
            liveCatalog.services.task.selection = edit.task.selection;
          }
          return jsonResponse({ catalog: liveCatalog });
        }
        return jsonResponse({});
      }),
    );

    let settingsRef: ReturnType<typeof useSettings> | null = null;
    let activeSelect: HTMLSelectElement | null = null;
    const recorder = createSelectRecorder(() => activeSelect);

    render(
      <AppShellProvider>
        <SettingsProvider>
          <SettingsCapture
            onValue={(s) => {
              settingsRef = s;
            }}
          />
          <Profiler id="task-models" onRender={recorder.onRender}>
            <TaskModelsWorkspace />
          </Profiler>
        </SettingsProvider>
      </AppShellProvider>,
    );

    await waitFor(() => expect(settingsRef?.settingsLoading).toBe(false));

    const titleSelect = screen.getByLabelText(
      "Conversation titles",
    ) as HTMLSelectElement;
    activeSelect = titleSelect;
    expect(titleSelect.value).toBe("global");

    const gate1 = deferred<void>();
    gates.push({ gate: gate1 });
    const startIdx1 = recorder.values.length;
    fireEvent.change(titleSelect, {
      target: { value: "llm:llm-prof-1:llm-mod-1" },
    });

    expect(titleSelect.value).toBe("llm:llm-prof-1:llm-mod-1");
    expect(titleSelect.disabled).toBe(false);
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill(
        "llm:llm-prof-1:llm-mod-1",
      ),
    );
    expect(recorder.disabledStates.slice(startIdx1).every((d) => !d)).toBe(true);

    await act(async () => {
      gate1.resolve();
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(
        settingsRef?.catalog.services.task.overrides?.session_title?.selection
          ?.model_id,
      ).toBe("llm-mod-1"),
    );
    expect(titleSelect.value).toBe("llm:llm-prof-1:llm-mod-1");
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill(
        "llm:llm-prof-1:llm-mod-1",
      ),
    );

    // Delayed failure reverts to server value "llm:llm-prof-1:llm-mod-1".
    const gate2 = deferred<void>();
    gates.push({ gate: gate2, fail: true });
    const startIdx2 = recorder.values.length;
    fireEvent.change(titleSelect, {
      target: { value: "llm:llm-prof-1:llm-mod-2" },
    });
    expect(recorder.values.slice(startIdx2)).toEqual(
      Array(recorder.values.slice(startIdx2).length).fill(
        "llm:llm-prof-1:llm-mod-2",
      ),
    );

    await act(async () => {
      gate2.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Task save rejected/,
    );
    expect(titleSelect.value).toBe("llm:llm-prof-1:llm-mod-1");

    // Rapid A -> B -> C on the same row: stays on latest choice even when B settles.
    const gate3 = deferred<void>();
    const gate4 = deferred<void>();
    gates.push({ gate: gate3 }, { gate: gate4 });
    const startIdx3B = recorder.values.length;
    fireEvent.change(titleSelect, {
      target: { value: "llm:llm-prof-1:llm-mod-2" },
    });
    expect(recorder.values.slice(startIdx3B)).toEqual(
      Array(recorder.values.slice(startIdx3B).length).fill(
        "llm:llm-prof-1:llm-mod-2",
      ),
    );
    const startIdx3 = recorder.values.length;
    fireEvent.change(titleSelect, { target: { value: "global" } });
    expect(recorder.values.slice(startIdx3)).toEqual(
      Array(recorder.values.slice(startIdx3).length).fill("global"),
    );

    await act(async () => {
      gate3.resolve();
      await Promise.resolve();
    });
    expect(titleSelect.value).toBe("global");
    expect(recorder.values.slice(startIdx3)).toEqual(
      Array(recorder.values.slice(startIdx3).length).fill("global"),
    );

    await act(async () => {
      gate4.resolve();
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(settingsRef?.catalog.services.task.overrides?.session_title?.mode).toBe(
        "global",
      ),
    );
    expect(recorder.values.slice(startIdx3)).toEqual(
      Array(recorder.values.slice(startIdx3).length).fill("global"),
    );
  });

  it("keeps AdminProvidersWorkspace Interface protocol dropdown stable during delayed save and reverts on failure", async () => {
    let liveCatalog = makeCatalog();
    const gates: Array<{
      gate: ReturnType<typeof deferred<void>>;
      fail?: boolean;
    }> = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input);
        if (url === "/api/auth/status") {
          return jsonResponse({ enabled: false, authenticated: true });
        }
        if (url === "/api/settings" || url === "/api/settings/ui") {
          return jsonResponse({
            catalog: liveCatalog,
            ui: {
              theme: "snow",
              language: "en",
              response_language: "en",
              authenticated: true,
              language_configured: true,
            },
            providers: PROVIDERS,
            connection_targets: [
              {
                id: "openai",
                label: "OpenAI",
                services: { llm: { binding: "openai", enabled: true } },
              },
            ],
          });
        }
        if (url === "/api/settings/apply/registry" && init?.method === "POST") {
          const entry = gates.shift();
          if (entry) {
            await entry.gate.promise;
            if (entry.fail) {
              return jsonResponse({ detail: "Protocol rejected" }, 500);
            }
          }
          const edit = JSON.parse(String(init.body)) as {
            ref: { connection_id?: string };
            fields: Record<string, unknown>;
          };
          liveCatalog = structuredClone(liveCatalog);
          const conn = liveCatalog.connections!.find(
            (c) => c.id === edit.ref.connection_id,
          )!;
          Object.assign(conn, edit.fields);
          return jsonResponse({ catalog: liveCatalog });
        }
        return jsonResponse({});
      }),
    );

    let settingsRef: ReturnType<typeof useSettings> | null = null;
    let activeSelect: HTMLSelectElement | null = null;
    const recorder = createSelectRecorder(() => activeSelect);

    render(
      <AppShellProvider>
        <SettingsProvider>
          <SettingsCapture
            onValue={(s) => {
              settingsRef = s;
            }}
          />
          <Profiler id="admin-providers" onRender={recorder.onRender}>
            <AdminProvidersWorkspace />
          </Profiler>
        </SettingsProvider>
      </AppShellProvider>,
    );

    await waitFor(() => expect(settingsRef?.settingsLoading).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: /^OpenAI/ }));

    const protocolSelect = screen.getByLabelText(
      "Interface protocol",
    ) as HTMLSelectElement;
    activeSelect = protocolSelect;
    expect(protocolSelect.value).toBe("auto");

    const gate1 = deferred<void>();
    gates.push({ gate: gate1 });
    const startIdx1 = recorder.values.length;
    fireEvent.change(protocolSelect, {
      target: { value: "openai_responses" },
    });

    expect(protocolSelect.value).toBe("openai_responses");
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill("openai_responses"),
    );

    await act(async () => {
      gate1.resolve();
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(settingsRef?.catalog.connections?.[0].api_format).toBe(
        "openai_responses",
      ),
    );
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill("openai_responses"),
    );

    // Delayed failure reverts to "openai_responses".
    const gate2 = deferred<void>();
    gates.push({ gate: gate2, fail: true });
    const startIdx2 = recorder.values.length;
    fireEvent.change(protocolSelect, { target: { value: "openai_chat" } });
    expect(recorder.values.slice(startIdx2)).toEqual(
      Array(recorder.values.slice(startIdx2).length).fill("openai_chat"),
    );

    await act(async () => {
      gate2.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Protocol rejected/,
    );
    expect(protocolSelect.value).toBe("openai_responses");
  });

  it("keeps ModelsWorkspace provider and reasoning selects stable during delayed save and reverts on failure", async () => {
    let liveCatalog = makeCatalog();
    const gates: Array<{
      gate: ReturnType<typeof deferred<void>>;
      fail?: boolean;
    }> = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input);
        if (url === "/api/auth/status") {
          return jsonResponse({ enabled: false, authenticated: true });
        }
        if (url === "/api/settings" || url === "/api/settings/ui") {
          return jsonResponse({
            catalog: liveCatalog,
            ui: {
              theme: "snow",
              language: "en",
              response_language: "en",
              authenticated: true,
              language_configured: true,
            },
            providers: PROVIDERS,
            connection_targets: [
              {
                id: "openai",
                label: "OpenAI",
                services: { llm: { binding: "openai", enabled: true } },
              },
              {
                id: "deepseek",
                label: "DeepSeek",
                services: { llm: { binding: "deepseek", enabled: true } },
              },
            ],
          });
        }
        if (url === "/api/settings/apply/registry" && init?.method === "POST") {
          const entry = gates.shift();
          if (entry) {
            await entry.gate.promise;
            if (entry.fail) {
              return jsonResponse({ detail: "Model update rejected" }, 500);
            }
          }
          const edit = JSON.parse(String(init.body)) as {
            service: "llm";
            profile_id: string;
            model: Catalog["services"]["llm"]["profiles"][0]["models"][0];
          };
          liveCatalog = structuredClone(liveCatalog);
          const profile = liveCatalog.services[edit.service].profiles.find(
            (p) => p.id === edit.profile_id,
          )!;
          const idx = profile.models.findIndex((m) => m.id === edit.model.id);
          profile.models[idx] = edit.model;
          return jsonResponse({ catalog: liveCatalog });
        }
        return jsonResponse({});
      }),
    );

    let settingsRef: ReturnType<typeof useSettings> | null = null;
    let activeSelect: HTMLSelectElement | null = null;
    const recorder = createSelectRecorder(() => activeSelect);

    render(
      <AppShellProvider>
        <SettingsProvider>
          <SettingsCapture
            onValue={(s) => {
              settingsRef = s;
            }}
          />
          <Profiler id="models-workspace" onRender={recorder.onRender}>
            <ModelsWorkspace page="llm" />
          </Profiler>
        </SettingsProvider>
      </AppShellProvider>,
    );

    await waitFor(() => expect(settingsRef?.settingsLoading).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "OpenAI GPT gpt-4o" }));

    const providerSelect = screen.getByLabelText(
      "Configured provider",
    ) as HTMLSelectElement;
    activeSelect = providerSelect;
    expect(providerSelect.value).toBe("connection:conn-1");

    const gate1 = deferred<void>();
    gates.push({ gate: gate1 });
    const startIdx1 = recorder.values.length;
    fireEvent.change(providerSelect, { target: { value: "connection:conn-2" } });

    expect(providerSelect.value).toBe("connection:conn-2");
    expect(providerSelect.disabled).toBe(false);
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill("connection:conn-2"),
    );

    await act(async () => {
      gate1.resolve();
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(
        settingsRef?.catalog.services.llm.profiles[0].models[0].provider_ref
          ?.connection_id,
      ).toBe("conn-2"),
    );
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill("connection:conn-2"),
    );

    const gate2 = deferred<void>();
    gates.push({ gate: gate2, fail: true });
    const startIdx2 = recorder.values.length;
    fireEvent.change(providerSelect, { target: { value: "connection:conn-1" } });
    expect(recorder.values.slice(startIdx2)).toEqual(
      Array(recorder.values.slice(startIdx2).length).fill("connection:conn-1"),
    );

    await act(async () => {
      gate2.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Model update rejected/,
    );
    expect(providerSelect.value).toBe("connection:conn-2");

    // Reasoning effort inside ModelsWorkspace
    const reasoningSelect = screen.getByLabelText(
      "Reasoning effort",
    ) as HTMLSelectElement;
    activeSelect = reasoningSelect;
    expect(reasoningSelect.value).toBe("");

    const gate3 = deferred<void>();
    gates.push({ gate: gate3 });
    const startIdx3 = recorder.values.length;
    fireEvent.change(reasoningSelect, { target: { value: "medium" } });
    expect(recorder.values.slice(startIdx3)).toEqual(
      Array(recorder.values.slice(startIdx3).length).fill("medium"),
    );

    await act(async () => {
      gate3.resolve();
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(
        settingsRef?.catalog.services.llm.profiles[0].models[0]
          .reasoning_effort,
      ).toBe("medium"),
    );
    expect(recorder.values.slice(startIdx3)).toEqual(
      Array(recorder.values.slice(startIdx3).length).fill("medium"),
    );
  });

  it("keeps DocumentParsingSettingsSection image description model and parser dropdowns stable during delayed save", async () => {
    let docParsing: Record<string, unknown> = {
      engine: "text_only",
      image_description_model: null,
      engines: {
        text_only: {},
      },
      available_engines: [
        {
          id: "text_only",
          name: "Text-only",
          description: "",
          needs_local_models: false,
          available: true,
        },
      ],
      readiness: {},
    };
    const gates: Array<{
      gate: ReturnType<typeof deferred<void>>;
      fail?: boolean;
    }> = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input);
        if (url === "/api/settings/llm-options") {
          return jsonResponse({
            active: null,
            options: [
              {
                profile_id: "vision",
                model_id: "img",
                profile_name: "Pictures",
                model_name: "Vision",
                model: "vision-1",
                provider: "openai",
                supports_vision: true,
                is_active_default: false,
              },
            ],
          });
        }
        if (url === "/api/settings/document-parsing") {
          if (init?.method === "PUT") {
            const entry = gates.shift();
            if (entry) {
              await entry.gate.promise;
              if (entry.fail) {
                return jsonResponse({ detail: "Parsing save rejected" }, 500);
              }
            }
            const body = JSON.parse(String(init.body)) as Record<
              string,
              unknown
            >;
            if ("image_description_model" in body) {
              docParsing = {
                ...docParsing,
                image_description_model: body.image_description_model,
              };
            }
            if (body.engines && typeof body.engines === "object") {
              const engines = {
                ...(docParsing.engines as Record<string, Record<string, unknown>>),
              };
              for (const [k, v] of Object.entries(
                body.engines as Record<string, Record<string, unknown>>,
              )) {
                engines[k] = { ...(engines[k] ?? {}), ...v };
              }
              docParsing = { ...docParsing, engines };
            }
          }
          return jsonResponse(docParsing);
        }
        return jsonResponse({});
      }),
    );

    let activeSelect: HTMLSelectElement | null = null;
    const recorder = createSelectRecorder(() => activeSelect);

    render(
      <Profiler id="doc-parsing" onRender={recorder.onRender}>
        <DocumentParsingSettingsSection />
      </Profiler>,
    );

    await screen.findByRole("option", { name: "Pictures / Vision" });

    const imgSelect = screen.getByLabelText(
      "Image description model",
    ) as HTMLSelectElement;
    activeSelect = imgSelect;
    expect(imgSelect.value).toBe("");

    const gate1 = deferred<void>();
    gates.push({ gate: gate1 });
    const startIdx1 = recorder.values.length;
    fireEvent.change(imgSelect, { target: { value: '["vision","img"]' } });

    expect(imgSelect.value).toBe('["vision","img"]');
    expect(imgSelect.disabled).toBe(false);
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill('["vision","img"]'),
    );

    await act(async () => {
      gate1.resolve();
      await Promise.resolve();
    });
    expect(imgSelect.value).toBe('["vision","img"]');
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill('["vision","img"]'),
    );

  });

  it("keeps user settings dropdowns (General and Appearance) stable during delayed save and reverts on failure", async () => {
    let serverUi: Record<string, unknown> = {
      theme: "snow",
      language: "en",
      response_language: "en",
      content_font_scale: 100,
      content_line_spacing: "normal",
      code_block_theme: "oneDark",
      code_block_show_line_numbers: false,
      code_block_wrap_long_lines: false,
      authenticated: true,
      language_configured: true,
    };
    const gates: Array<{
      gate: ReturnType<typeof deferred<void>>;
      fail?: boolean;
    }> = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input);
        if (url === "/api/auth/status") {
          return jsonResponse({ enabled: false, authenticated: true });
        }
        if (url === "/api/settings") {
          return jsonResponse({
            catalog: defaultCatalog(),
            ui: serverUi,
          });
        }
        if (url === "/api/settings/ui") {
          if (init?.method === "PUT") {
            const entry = gates.shift();
            if (entry) {
              await entry.gate.promise;
              if (entry.fail) {
                return jsonResponse({ detail: "UI write rejected" }, 500);
              }
            }
            serverUi = { ...serverUi, ...JSON.parse(String(init.body)) };
          }
          return jsonResponse(serverUi);
        }
        return jsonResponse({});
      }),
    );

    let settingsRef: ReturnType<typeof useSettings> | null = null;
    let activeSelect: HTMLSelectElement | null = null;
    const recorder = createSelectRecorder(() => activeSelect);

    render(
      <AppShellProvider>
        <SettingsProvider>
          <UiSettingsProvider>
            <SettingsCapture
              onValue={(s) => {
                settingsRef = s;
              }}
            />
            <Profiler id="user-settings" onRender={recorder.onRender}>
              <GeneralSettingsSection />
              <AppearanceSettingsSection />
            </Profiler>
          </UiSettingsProvider>
        </SettingsProvider>
      </AppShellProvider>,
    );

    await waitFor(() => expect(settingsRef?.settingsLoading).toBe(false));

    // User: Model output language
    const responseSelect = screen.getByLabelText(
      "Model output language",
    ) as HTMLSelectElement;
    activeSelect = responseSelect;
    expect(responseSelect.value).toBe("en");

    const gate1 = deferred<void>();
    gates.push({ gate: gate1 });
    const startIdx1 = recorder.values.length;
    fireEvent.change(responseSelect, { target: { value: "zh" } });
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill("zh"),
    );

    await act(async () => {
      gate1.resolve();
      await Promise.resolve();
    });
    await waitFor(() => expect(serverUi.response_language).toBe("zh"));
    expect(recorder.values.slice(startIdx1)).toEqual(
      Array(recorder.values.slice(startIdx1).length).fill("zh"),
    );

    // User: Learning text size (delayed failure)
    const sizeSelect = screen.getByLabelText(
      "Learning text size",
    ) as HTMLSelectElement;
    activeSelect = sizeSelect;
    expect(sizeSelect.value).toBe("100");

    const gate2 = deferred<void>();
    gates.push({ gate: gate2, fail: true });
    const startIdx2 = recorder.values.length;
    fireEvent.change(sizeSelect, { target: { value: "150" } });
    expect(recorder.values.slice(startIdx2)).toEqual(
      Array(recorder.values.slice(startIdx2).length).fill("150"),
    );

    await act(async () => {
      gate2.resolve();
      await Promise.resolve();
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /UI write rejected/,
    );
    expect(sizeSelect.value).toBe("100");

    // User: Interface language (delayed success)
    const langSelect = screen.getByLabelText(
      "Interface language",
    ) as HTMLSelectElement;
    activeSelect = langSelect;
    expect(langSelect.value).toBe("en");

    const gate3 = deferred<void>();
    gates.push({ gate: gate3 });
    const startIdx3 = recorder.values.length;
    fireEvent.change(langSelect, { target: { value: "ja" } });
    expect(recorder.values.slice(startIdx3)).toEqual(
      Array(recorder.values.slice(startIdx3).length).fill("ja"),
    );
    await act(async () => {
      gate3.resolve();
      await Promise.resolve();
    });
    await waitFor(() => expect(serverUi.language).toBe("ja"));
    expect(recorder.values.slice(startIdx3)).toEqual(
      Array(recorder.values.slice(startIdx3).length).fill("ja"),
    );

    // User: Syntax theme (delayed success + failure rollback)
    const themeSelect = screen
      .getAllByRole("combobox")
      .find((el) =>
        Array.from(el.querySelectorAll("option")).some(
          (opt) => opt.getAttribute("value") === "tokyo-night-storm",
        ),
      ) as HTMLSelectElement;
    activeSelect = themeSelect;
    expect(themeSelect.value).toBe("oneDark");

    const gate4 = deferred<void>();
    gates.push({ gate: gate4 });
    const startIdx4 = recorder.values.length;
    fireEvent.change(themeSelect, {
      target: { value: "tokyo-night-storm" },
    });
    expect(recorder.values.slice(startIdx4)).toEqual(
      Array(recorder.values.slice(startIdx4).length).fill("tokyo-night-storm"),
    );
    await act(async () => {
      gate4.resolve();
      await Promise.resolve();
    });
    await waitFor(() =>
      expect(serverUi.code_block_theme).toBe("tokyo-night-storm"),
    );
    expect(recorder.values.slice(startIdx4)).toEqual(
      Array(recorder.values.slice(startIdx4).length).fill("tokyo-night-storm"),
    );
  });
});
