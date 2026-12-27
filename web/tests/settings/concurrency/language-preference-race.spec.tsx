// MIT-licensed project file (not derived from DeepTutor sources).
// Changing the reply language while an earlier change is still being saved.

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { LANGUAGE_STORAGE_KEY } from "@/context/app-shell-storage";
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
