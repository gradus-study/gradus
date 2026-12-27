// MIT-licensed project file (not derived from DeepTutor sources).
// The language chosen while the page starts, with none saved on the server.

import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { LANGUAGE_STORAGE_KEY, RESPONSE_LANGUAGE_STORAGE_KEY } from "@/context/app-shell-storage";
import { AppShellProvider } from "@/context/AppShellContext";
import GeneralSettingsSection from "@/features/settings/sections/GeneralSettingsSection";
import {
  SettingsProvider, defaultCatalog, useSettings,
} from "@/features/settings/store/SettingsStore";
import { UiSettingsProvider } from "@/features/settings/store/UiSettingsProvider";

initI18n("en");
import {
  deferred, jsonResponse, requestUrl, SettingsCapture, resetConcurrencyTest,
  cleanupConcurrencyTest,
} from "@/tests/helpers/settings-concurrency";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/settings/general",
}));
beforeEach(resetConcurrencyTest);
afterEach(cleanupConcurrencyTest);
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
          return (await slowStartupUi.promise).clone();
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
