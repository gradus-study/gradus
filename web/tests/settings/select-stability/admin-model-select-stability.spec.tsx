// MIT-licensed project file (not derived from DeepTutor sources).
// The selects of the admin model pages show the new choice at once.

import { Profiler } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { AppShellProvider } from "@/context/AppShellContext";
import { AdminModelsWorkspace } from "@/components/settings/admin/AdminModelsWorkspace";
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
