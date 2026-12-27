// MIT-licensed project file (not derived from DeepTutor sources).
// A late answer to an earlier save does not undo a newer one.

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { AppShellProvider } from "@/context/AppShellContext";
import { TaskModelsWorkspace } from "@/components/settings/TaskModelsWorkspace";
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
