// MIT-licensed project file (not derived from DeepTutor sources).
// The selects of the task models show the new choice at once.

import { Profiler } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { AppShellProvider } from "@/context/AppShellContext";
import { TaskModelsWorkspace } from "@/components/settings/TaskModelsWorkspace";
import { SettingsProvider, useSettings } from "@/features/settings/store/SettingsStore";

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
