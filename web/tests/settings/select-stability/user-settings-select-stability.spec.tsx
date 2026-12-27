// MIT-licensed project file (not derived from DeepTutor sources).
// The selects of a student's own settings show the new choice at once.

import { Profiler } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { AppShellProvider } from "@/context/AppShellContext";
import AppearanceSettingsSection from "@/features/settings/sections/AppearanceSettingsSection";
import GeneralSettingsSection from "@/features/settings/sections/GeneralSettingsSection";
import {
  SettingsProvider, defaultCatalog, useSettings,
} from "@/features/settings/store/SettingsStore";
import { UiSettingsProvider } from "@/features/settings/store/UiSettingsProvider";

initI18n("en");
import {
  deferred, jsonResponse, requestUrl, SettingsCapture, createSelectRecorder, resetSettingsTest,
  cleanupSettingsTest,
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
