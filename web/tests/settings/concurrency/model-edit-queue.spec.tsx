// MIT-licensed project file (not derived from DeepTutor sources).
// Edits of one model are saved in the order they were made.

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
  deferred, jsonResponse, requestUrl, makeCatalog, SettingsCapture, resetConcurrencyTest,
  cleanupConcurrencyTest,
} from "@/tests/helpers/settings-concurrency";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/settings/general",
}));
beforeEach(resetConcurrencyTest);
afterEach(cleanupConcurrencyTest);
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
