// Modified by the Gradus project, 2026.
import React, { useEffect } from "react";
import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import {
  SettingsProvider,
  useSettings,
} from "@/features/settings/store/SettingsStore";
import { THEME_STORAGE_KEY } from "@/lib/theme";
import { SKIN_STORAGE_KEY } from "@/lib/theme-skins";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));

let settings: ReturnType<typeof useSettings>;
let settingsOk = true;
let serverTheme = "system";
let fetchControl: ReturnType<typeof stubFetch>;

function installFetch(ok: boolean, theme: string) {
  settingsOk = ok;
  serverTheme = theme;
}

function Capture() {
  const value = useSettings();
  useEffect(() => {
    settings = value;
  }, [value]);
  return null;
}

async function ready() {
  render(
    <AppShellTestProvider
      value={{
        codeBlockTheme: "github",
        codeBlockShowLineNumbers: false,
        codeBlockWrapLongLines: false,
      }}
    >
      <SettingsProvider>
        <Capture />
      </SettingsProvider>
    </AppShellTestProvider>,
  );
  await waitFor(() => expect(settings.settingsLoading).toBe(false));
}

function uiPuts() {
  return fetchControl.calls.filter(
    (c) => c.pathname === "/api/settings/ui" && c.method === "PUT",
  );
}

beforeEach(() => {
  localStorage.clear();
  // These cases check the upstream palette classes; Clarity (the default skin)
  // maps every palette onto light/dark only (tests/theme-follow-system.spec.tsx).
  localStorage.setItem(SKIN_STORAGE_KEY, "deeptutor");
  document.documentElement.className = "";
  settingsOk = true;
  serverTheme = "system";
  fetchControl = stubFetch((request) => {
    if (request.pathname === "/api/settings" && request.method === "GET") {
      if (!settingsOk) return jsonResponse({ detail: "down" }, 503);
      return jsonResponse({
        ui: {
          theme: serverTheme,
          language: "en",
          response_language: "en",
          code_block_theme: "github",
          code_block_show_line_numbers: false,
          code_block_wrap_long_lines: false,
        },
      });
    }
    if (request.pathname === "/api/system/status") {
      return jsonResponse({ detail: "down" }, 503);
    }
    return jsonResponse({ draft: null });
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

it("shows a stored palette after settings fail to load, instead of the system placeholder", async () => {
  localStorage.setItem(THEME_STORAGE_KEY, "glass");
  installFetch(false, "system");

  await ready();

  expect(settings.settingsError).toBeTruthy();
  expect(settings.theme).toBe("glass");
});

it("applies a theme the user picks even when settings failed to load", async () => {
  localStorage.setItem(THEME_STORAGE_KEY, "glass");
  installFetch(false, "system");
  await ready();

  await act(async () => {
    await settings.updateLanguage("zh");
    await settings.updateTheme("dark");
  });

  expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
  expect(document.documentElement.classList.contains("theme-snow")).toBe(false);
  expect(document.documentElement.classList.contains("dark")).toBe(true);
  const puts = uiPuts();
  expect(puts).toHaveLength(1);
  const body = puts[0].json() as Record<string, unknown>;
  expect(body.language).toBe("zh");
  expect(body).not.toHaveProperty("theme");
});

it("does not persist system when nothing is stored and settings fail to load", async () => {
  installFetch(false, "system");
  await ready();

  await act(async () => {
    await settings.updateLanguage("zh");
  });

  expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
  const body = uiPuts()[0].json() as Record<string, unknown>;
  expect(body).not.toHaveProperty("theme");
});

it("keeps the local theme when the server has a different one", async () => {
  localStorage.setItem(THEME_STORAGE_KEY, "glass");
  installFetch(true, "dark");
  await ready();

  expect(settings.theme).toBe("glass");
  await act(async () => {
    await settings.updateLanguage("zh");
  });

  const body = uiPuts()[0].json() as Record<string, unknown>;
  expect(body).not.toHaveProperty("theme");
  expect(body.language).toBe("zh");
  expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("glass");
});

it("seeds an empty browser from the account theme exactly once", async () => {
  installFetch(true, "dark");
  await ready();

  expect(settings.theme).toBe("dark");
  expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");

  // A later load with a different account value must not win.
  installFetch(true, "snow");
  await act(async () => {
    await settings.reloadSettings();
  });

  expect(settings.theme).toBe("dark");
  expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
});

it("choosing a theme never writes it to the settings API", async () => {
  localStorage.setItem(THEME_STORAGE_KEY, "snow");
  installFetch(true, "snow");
  await ready();

  await act(async () => {
    await settings.updateTheme("dark");
  });

  expect(settings.theme).toBe("dark");
  expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");

  expect(uiPuts()).toHaveLength(0);
  const bodies = fetchControl.calls
    .map((c) => c.json())
    .filter((body): body is Record<string, unknown> => body !== null && typeof body === "object");
  expect(bodies.some((body) => "theme" in body)).toBe(false);
});
