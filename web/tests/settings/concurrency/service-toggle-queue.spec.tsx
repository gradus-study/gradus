// MIT-licensed project file (not derived from DeepTutor sources).
// Services switched on and off quickly end as the last click left them.

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { AppShellProvider } from "@/context/AppShellContext";
import { AdminProvidersWorkspace } from "@/components/settings/admin/AdminProvidersWorkspace";
import { SettingsProvider, useSettings } from "@/features/settings/store/SettingsStore";

initI18n("en");
import {
  deferred, jsonResponse, requestUrl, makeCatalog, SettingsCapture, resetConcurrencyTest,
  cleanupConcurrencyTest,
} from "@/tests/helpers/settings-concurrency";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/settings/general",
}));
beforeEach(resetConcurrencyTest);
afterEach(cleanupConcurrencyTest);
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
