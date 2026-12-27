// MIT-licensed project file (not derived from DeepTutor sources).
// The selects of a provider and its models show the new choice at once.

import { Profiler } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { AppShellProvider } from "@/context/AppShellContext";
import { AdminProvidersWorkspace } from "@/components/settings/admin/AdminProvidersWorkspace";
import { ModelsWorkspace } from "@/components/settings/ModelsWorkspace";
import {
  SettingsProvider, useSettings, type Catalog,
} from "@/features/settings/store/SettingsStore";

initI18n("en");
import {
  deferred, jsonResponse, requestUrl, makeCatalog, PROVIDERS, SettingsCapture,
  createSelectRecorder, resetSettingsTest, cleanupSettingsTest,
} from "@/tests/helpers/settings-select-stability";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/admin/llm",
}));

vi.mock("next/dynamic", () => ({
  default: () => () => <div data-testid="code-preview" />,
}));
beforeEach(resetSettingsTest);
afterEach(cleanupSettingsTest);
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
