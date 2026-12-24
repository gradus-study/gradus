// MIT-licensed project file (not derived from DeepTutor sources).
import React, { useEffect } from "react";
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
import {
  LANGUAGE_STORAGE_KEY,
  RESPONSE_LANGUAGE_STORAGE_KEY,
} from "@/context/app-shell-storage";
import { AppShellProvider } from "@/context/AppShellContext";
import { AdminModelsWorkspace } from "@/components/settings/admin/AdminModelsWorkspace";
import { AdminProvidersWorkspace } from "@/components/settings/admin/AdminProvidersWorkspace";
import { InlineTextConfirmField } from "@/components/settings/InlineSettingField";
import { TaskModelsWorkspace } from "@/components/settings/TaskModelsWorkspace";
import GeneralSettingsSection from "@/features/settings/sections/GeneralSettingsSection";
import NetworkSettingsPage from "@/features/settings/sections/NetworkSettingsSection";
import {
  SettingsProvider,
  defaultCatalog,
  useSettings,
  type Catalog,
} from "@/features/settings/store/SettingsStore";
import { UiSettingsProvider } from "@/features/settings/store/UiSettingsProvider";

initI18n("en");

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/settings/general",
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

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("concurrent settings saves and race guards", () => {
  it("serializes rapid edits to two fields on the same model so the server receives both changes", async () => {
    let liveCatalog = makeCatalog();
    const firstWriteGate = deferred<void>();
    let registryWrites = 0;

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
            providers: {
              llm: [
                {
                  value: "openai",
                  label: "OpenAI",
                  base_url: "https://api.openai.com/v1",
                },
              ],
              task: [],
              embedding: [],
              search: [],
              tts: [],
              stt: [],
            },
            connection_targets: [],
          });
        }
        if (url === "/api/settings/apply/registry" && init?.method === "POST") {
          registryWrites += 1;
          const callIndex = registryWrites;
          if (callIndex === 1) {
            await firstWriteGate.promise;
          }
          const edit = JSON.parse(String(init.body)) as {
            model: Catalog["services"]["llm"]["profiles"][0]["models"][0];
          };
          liveCatalog = structuredClone(liveCatalog);
          liveCatalog.services.llm.profiles[0].models[0] = edit.model;
          return jsonResponse({ catalog: liveCatalog });
        }
        return jsonResponse({});
      }),
    );

    let settingsRef: ReturnType<typeof useSettings> | null = null;
    render(
      <AppShellProvider>
        <SettingsProvider>
          <SettingsCapture
            onValue={(s) => {
              settingsRef = s;
            }}
          />
          <AdminModelsWorkspace initialTab="llm" />
        </SettingsProvider>
      </AppShellProvider>,
    );

    await waitFor(() => expect(settingsRef?.settingsLoading).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: "GPT" }));

    const nameInput = screen.getByLabelText("Display name");
    fireEvent.change(nameInput, { target: { value: "GPT Updated" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));

    // While the first whole-object write is still in flight, change Reasoning effort too.
    const effortSelect = screen.getByLabelText("Reasoning effort");
    fireEvent.change(effortSelect, { target: { value: "high" } });

    // Only the first request should have been dispatched so far (serialized queue).
    await waitFor(() => expect(registryWrites).toBe(1));

    await act(async () => {
      firstWriteGate.resolve();
    });

    await waitFor(() => expect(registryWrites).toBe(2));
    expect(liveCatalog.services.llm.profiles[0].models[0]).toMatchObject({
      name: "GPT Updated",
      reasoning_effort: "high",
    });
  });

  it("serializes rapid service override toggles in AdminProvidersWorkspace so both services stay enabled", async () => {
    let liveCatalog = makeCatalog();
    const firstWriteGate = deferred<void>();
    let registryWrites = 0;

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
            providers: {
              llm: [{ value: "openai", label: "OpenAI", api_formats: ["auto"] }],
              task: [],
              embedding: [],
              search: [],
              tts: [],
              stt: [],
            },
            connection_targets: [
              {
                id: "openai",
                label: "OpenAI",
                services: {
                  llm: { binding: "openai", enabled: true },
                  embedding: { binding: "openai", enabled: false },
                },
              },
            ],
          });
        }
        if (url === "/api/settings/apply/registry" && init?.method === "POST") {
          registryWrites += 1;
          if (registryWrites === 1) await firstWriteGate.promise;
          const edit = JSON.parse(String(init.body)) as {
            fields: Record<string, unknown>;
          };
          liveCatalog = structuredClone(liveCatalog);
          Object.assign(liveCatalog.connections![0], edit.fields);
          return jsonResponse({ catalog: liveCatalog });
        }
        return jsonResponse({});
      }),
    );

    const settingsRef: { current: ReturnType<typeof useSettings> | null } = {
      current: null,
    };
    render(
      <AppShellProvider>
        <SettingsProvider>
          <SettingsCapture
            onValue={(s) => {
              settingsRef.current = s;
            }}
          />
          <AdminProvidersWorkspace />
        </SettingsProvider>
      </AppShellProvider>,
    );

    await waitFor(() => expect(settingsRef.current?.settingsLoading).toBe(false));
    fireEvent.click(screen.getByRole("button", { name: /^OpenAI/ }));

    fireEvent.click(screen.getByRole("button", { name: "Embedding models" }));
    fireEvent.click(screen.getByRole("button", { name: "Speech-to-Text" }));

    await waitFor(() => expect(registryWrites).toBe(1));
    await act(async () => {
      firstWriteGate.resolve();
    });
    await waitFor(() => expect(registryWrites).toBe(2));

    expect(liveCatalog.connections?.[0]?.service_overrides).toMatchObject({
      embedding: expect.objectContaining({ enabled: true }),
      stt: expect.objectContaining({ enabled: true }),
    });
  });

  it("serializes rapid edits on NetworkSettingsSection so both port and base URL updates survive", async () => {
    let network = {
      backend_port: 8001,
      frontend_port: 3782,
      public_api_base: "",
      cors_origins: [] as string[],
    };
    const firstPut = deferred<void>();
    let putCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input);
        if (url === "/api/settings/network") {
          if (init?.method === "PUT") {
            putCount += 1;
            if (putCount === 1) await firstPut.promise;
            network = JSON.parse(String(init.body));
          }
          return jsonResponse({
            settings: network,
            effective: {
              backend_url: `http://localhost:${network.backend_port}`,
              frontend_url: `http://localhost:${network.frontend_port}`,
              browser_api_base: network.public_api_base || "http://localhost:8001",
              api_base_source: "default",
              cors_mode: "permissive",
              cors_origins: network.cors_origins,
              allow_remote_http_origins: false,
            },
            auth: {
              enabled: false,
              cookie_secure: false,
              cookie_samesite: "lax",
              cross_site_cookie_ready: false,
            },
            restart_required: false,
          });
        }
        return jsonResponse({});
      }),
    );

    render(<NetworkSettingsPage />);
    const backendPortInput = await screen.findByLabelText("Backend port");
    const publicBaseInput = screen.getByLabelText("Public API base");

    fireEvent.change(backendPortInput, { target: { value: "9001" } });
    fireEvent.keyDown(backendPortInput, { key: "Enter" });
    fireEvent.change(publicBaseInput, {
      target: { value: "https://api.gradus.test" },
    });
    fireEvent.keyDown(publicBaseInput, { key: "Enter" });

    await waitFor(() => expect(putCount).toBe(1));
    await act(async () => {
      firstPut.resolve();
    });
    await waitFor(() => expect(putCount).toBe(2));

    expect(network.backend_port).toBe(9001);
    expect(network.public_api_base).toBe("https://api.gradus.test");
  });

  it("ignores stale out-of-order registry responses so the newer save wins in the UI", async () => {
    const initialCatalog = makeCatalog();
    const firstResponse = deferred<Response>();
    const secondResponse = deferred<Response>();
    let writeCount = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = requestUrl(input);
        if (url === "/api/auth/status") {
          return jsonResponse({ enabled: false, authenticated: true });
        }
        if (url === "/api/settings" || url === "/api/settings/ui") {
          return jsonResponse({
            catalog: initialCatalog,
            ui: {
              theme: "snow",
              language: "en",
              response_language: "en",
              authenticated: true,
              language_configured: true,
            },
            task_kinds: [
              { id: "session_title", group: "chat", default: "global" },
              { id: "session_summary", group: "chat", default: "global" },
            ],
            providers: {
              llm: [{ value: "openai", label: "OpenAI" }],
              task: [],
              embedding: [],
              search: [],
              tts: [],
              stt: [],
            },
            connection_targets: [],
          });
        }
        if (url === "/api/settings/apply/registry" && init?.method === "POST") {
          writeCount += 1;
          return writeCount === 1 ? firstResponse.promise : secondResponse.promise;
        }
        return jsonResponse({});
      }),
    );

    const settingsRef: { current: ReturnType<typeof useSettings> | null } = {
      current: null,
    };
    render(
      <AppShellProvider>
        <SettingsProvider>
          <SettingsCapture
            onValue={(s) => {
              settingsRef.current = s;
            }}
          />
          <TaskModelsWorkspace />
        </SettingsProvider>
      </AppShellProvider>,
    );

    await waitFor(() => expect(settingsRef.current?.settingsLoading).toBe(false));

    const titleSelect = screen.getByLabelText("Conversation titles");
    const summarySelect = screen.getByLabelText("Conversation summaries");

    fireEvent.change(titleSelect, {
      target: { value: "llm:llm-prof-1:llm-mod-1" },
    });
    fireEvent.change(summarySelect, {
      target: { value: "llm:llm-prof-1:llm-mod-2" },
    });

    await waitFor(() => expect(writeCount).toBe(2));

    const olderCatalog = makeCatalog();
    olderCatalog.services.task.overrides = {
      session_title: {
        mode: "reference",
        selection: { profile_id: "llm-prof-1", model_id: "llm-mod-1" },
      },
    };
    const newerCatalog = makeCatalog();
    newerCatalog.services.task.overrides = {
      session_title: {
        mode: "reference",
        selection: { profile_id: "llm-prof-1", model_id: "llm-mod-1" },
      },
      session_summary: {
        mode: "reference",
        selection: { profile_id: "llm-prof-1", model_id: "llm-mod-2" },
      },
    };

    // Newer response resolves first, then older response resolves later.
    await act(async () => {
      secondResponse.resolve(jsonResponse({ catalog: newerCatalog }));
      await Promise.resolve();
    });
    expect(summarySelect).toHaveValue("llm:llm-prof-1:llm-mod-2");

    await act(async () => {
      firstResponse.resolve(jsonResponse({ catalog: olderCatalog }));
      await Promise.resolve();
    });

    expect(summarySelect).toHaveValue("llm:llm-prof-1:llm-mod-2");
    expect(
      settingsRef.current?.catalog.services.task.overrides?.session_summary,
    ).toEqual(
      newerCatalog.services.task.overrides.session_summary,
    );
  });

  it("keeps preference B in UI and localStorage when an earlier preference A fails", async () => {
    const failDeferred = deferred<Response>();
    const succeedDeferred = deferred<Response>();
    let uiPutCount = 0;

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
            ui: {
              theme: "snow",
              language: "en",
              response_language: "en",
              authenticated: true,
              language_configured: true,
              chat_response_timeout: 120,
            },
          });
        }
        if (url === "/api/settings/ui") {
          if (init?.method === "PUT") {
            uiPutCount += 1;
            return uiPutCount === 1
              ? failDeferred.promise
              : succeedDeferred.promise;
          }
          return jsonResponse({
            authenticated: true,
            language_configured: true,
            language: "en",
            response_language: "en",
          });
        }
        return jsonResponse({});
      }),
    );

    let settingsRef: ReturnType<typeof useSettings> | null = null;
    render(
      <AppShellProvider>
        <SettingsProvider>
          <UiSettingsProvider>
            <SettingsCapture
              onValue={(s) => {
                settingsRef = s;
              }}
            />
            <GeneralSettingsSection />
          </UiSettingsProvider>
        </SettingsProvider>
      </AppShellProvider>,
    );

    await waitFor(() => expect(settingsRef?.settingsLoading).toBe(false));

    const langSelect = screen.getByLabelText("Interface language");
    expect(langSelect).toHaveValue("en");

    // Fire A ("ja", will fail) then B ("zh", will succeed).
    fireEvent.change(langSelect, { target: { value: "ja" } });
    fireEvent.change(langSelect, { target: { value: "zh" } });

    await waitFor(() => expect(uiPutCount).toBe(1));
    await act(async () => {
      failDeferred.resolve(jsonResponse({ detail: "Rejected A" }, 500));
      await Promise.resolve();
    });

    // A's failure must NOT roll back B's optimistic value "zh".
    expect(langSelect).toHaveValue("zh");
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe("zh");

    await waitFor(() => expect(uiPutCount).toBe(2));
    await act(async () => {
      succeedDeferred.resolve(
        jsonResponse({
          language: "zh",
          response_language: "en",
        }),
      );
      await Promise.resolve();
    });

    expect(langSelect).toHaveValue("zh");
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe("zh");
  });

  it("discards a late unconfigured startup /api/settings/ui response when the user has already saved a language", async () => {
    vi.useFakeTimers();
    const slowStartupUi = deferred<Response>();
    const uiPuts: Array<Record<string, unknown>> = [];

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
            ui: {
              theme: "snow",
              language: "en",
              response_language: "en",
              authenticated: true,
              language_configured: false,
              chat_response_timeout: 120,
            },
          });
        }
        if (url === "/api/settings/ui") {
          if (init?.method === "PUT") {
            const body = JSON.parse(String(init.body)) as Record<string, unknown>;
            uiPuts.push(body);
            return jsonResponse(body);
          }
          return slowStartupUi.promise;
        }
        return jsonResponse({});
      }),
    );

    const settingsRef: { current: ReturnType<typeof useSettings> | null } = {
      current: null,
    };
    render(
      <AppShellProvider>
        <SettingsProvider>
          <UiSettingsProvider>
            <SettingsCapture
              onValue={(s) => {
                settingsRef.current = s;
              }}
            />
            <GeneralSettingsSection />
          </UiSettingsProvider>
        </SettingsProvider>
      </AppShellProvider>,
    );

    // Advance past the 1.5s startup gate and flush microtasks so settings finish loading.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500);
    });
    expect(settingsRef.current?.settingsLoading).toBe(false);

    // User selects and saves "zh" UI language and "ja" response language while startup GET /api/settings/ui is still in flight.
    const langSelect = screen.getByLabelText("Interface language");
    const responseSelect = screen.getByLabelText("Model output language");
    await act(async () => {
      fireEvent.change(langSelect, { target: { value: "zh" } });
      fireEvent.change(responseSelect, { target: { value: "ja" } });
      await Promise.resolve();
    });

    expect(uiPuts).toEqual([{ language: "zh" }, { response_language: "ja" }]);
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe("zh");
    expect(localStorage.getItem(RESPONSE_LANGUAGE_STORAGE_KEY)).toBe("ja");

    // Now the late startup response arrives saying the account was unconfigured ("en").
    await act(async () => {
      slowStartupUi.resolve(
        jsonResponse({
          authenticated: true,
          language_configured: false,
          language: "en",
          response_language: "en",
        }),
      );
      await Promise.resolve();
    });

    // Must keep the user's choices and must NOT fire a browser-language PUT.
    expect(langSelect).toHaveValue("zh");
    expect(responseSelect).toHaveValue("ja");
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe("zh");
    expect(localStorage.getItem(RESPONSE_LANGUAGE_STORAGE_KEY)).toBe("ja");
    expect(uiPuts).toEqual([{ language: "zh" }, { response_language: "ja" }]);
  });

  it("discards a late configured startup /api/settings/ui response when the user has already saved a language", async () => {
    vi.useFakeTimers();
    const slowStartupUi = deferred<Response>();
    const uiPuts: Array<Record<string, unknown>> = [];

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
            ui: {
              theme: "snow",
              language: "en",
              response_language: "en",
              authenticated: true,
              language_configured: true,
              chat_response_timeout: 120,
            },
          });
        }
        if (url === "/api/settings/ui") {
          if (init?.method === "PUT") {
            const body = JSON.parse(String(init.body)) as Record<string, unknown>;
            uiPuts.push(body);
            return jsonResponse(body);
          }
          return slowStartupUi.promise;
        }
        return jsonResponse({});
      }),
    );

    const settingsRef: { current: ReturnType<typeof useSettings> | null } = {
      current: null,
    };
    render(
      <AppShellProvider>
        <SettingsProvider>
          <UiSettingsProvider>
            <SettingsCapture
              onValue={(s) => {
                settingsRef.current = s;
              }}
            />
            <GeneralSettingsSection />
          </UiSettingsProvider>
        </SettingsProvider>
      </AppShellProvider>,
    );

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500);
    });
    expect(settingsRef.current?.settingsLoading).toBe(false);

    const langSelect = screen.getByLabelText("Interface language");
    await act(async () => {
      fireEvent.change(langSelect, { target: { value: "ja" } });
      await Promise.resolve();
    });

    await act(async () => {
      slowStartupUi.resolve(
        jsonResponse({
          authenticated: true,
          language_configured: true,
          language: "en",
          response_language: "en",
        }),
      );
      await Promise.resolve();
    });

    expect(langSelect).toHaveValue("ja");
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe("ja");
    expect(uiPuts).toEqual([{ language: "ja" }]);
  });

  it("keeps focus on InlineTextConfirmField while saving and after save completes", async () => {
    const saveGate = deferred<void>();
    const onCommit = vi.fn(async () => {
      await saveGate.promise;
    });

    render(
      <InlineTextConfirmField
        ariaLabel="Endpoint name"
        value="Initial"
        onCommit={onCommit}
      />,
    );

    const input = screen.getByLabelText("Endpoint name") as HTMLInputElement;
    input.focus();
    expect(document.activeElement).toBe(input);

    fireEvent.change(input, { target: { value: "Updated" } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(input).toHaveAttribute("readonly");
    expect(input).not.toBeDisabled();
    expect(document.activeElement).toBe(input);

    await act(async () => {
      saveGate.resolve();
      await Promise.resolve();
    });

    expect(input).not.toHaveAttribute("readonly");
    expect(document.activeElement).toBe(input);
  });
});
