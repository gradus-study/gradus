// Modified by the Gradus project, 2026.
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AppShellProvider, useAppShell } from "@/context/AppShellContext";
import { initI18n } from "@/i18n/init";
import ThemeScript from "@/components/ThemeScript";
import AppearanceSettingsSection from "@/features/settings/sections/AppearanceSettingsSection";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";
import { renderWithSettings } from "@/tests/helpers/settings-shell";
import {
  THEME_STORAGE_KEY,
  getStoredTheme,
  initializeTheme,
  paletteClasses,
  setClarityAppearance,
  setSkinPreference,
  setTheme,
} from "@/lib/theme";
import {
  CLARITY_APPEARANCE_STORAGE_KEY,
  RADIX_APPEARANCE_STORAGE_KEY,
  SKIN_STORAGE_KEY,
  SKINS,
} from "@/lib/theme-skins";

initI18n("en");

vi.mock("next/dynamic", () => ({
  default: () => () => <div data-testid="code-preview" />,
}));

vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

/** The Appearance tab under the real settings store; the account has no theme of its own. */
function showAppearance() {
  const { calls } = stubFetch((request) => {
    if (request.pathname === "/api/settings" && request.method === "GET") {
      return jsonResponse({ ui: { language: "en" } });
    }
    return undefined;
  });
  return renderWithSettings(<AppearanceSettingsSection />, calls);
}

type SchemeListener = (event: { matches: boolean; media: string }) => void;

function installColorScheme(initialDark: boolean) {
  let dark = initialDark;
  const listeners = new Set<SchemeListener>();
  const query = "(prefers-color-scheme: dark)";
  const media = {
    get matches() {
      return dark;
    },
    media: query,
    onchange: null as ((event: { matches: boolean; media: string }) => void) | null,
    addListener(listener: SchemeListener) {
      listeners.add(listener);
    },
    removeListener(listener: SchemeListener) {
      listeners.delete(listener);
    },
    addEventListener(_type: string, listener: SchemeListener) {
      listeners.add(listener);
    },
    removeEventListener(_type: string, listener: SchemeListener) {
      listeners.delete(listener);
    },
    dispatchEvent() {
      return false;
    },
    listenerCount() {
      return listeners.size;
    },
    setDark(next: boolean) {
      dark = next;
      const event = { matches: next, media: query };
      for (const listener of [...listeners]) listener(event);
    },
  };

  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    value: (requested: string) =>
      requested === query
        ? media
        : {
            matches: false,
            media: requested,
            onchange: null,
            addListener() {},
            removeListener() {},
            addEventListener() {},
            removeEventListener() {},
            dispatchEvent() {
              return false;
            },
          },
  });

  return media;
}

function runThemeScript() {
  const view = render(<ThemeScript />);
  const code = view.container.querySelector("script")?.textContent ?? "";
  expect(code).not.toBe("");
  new Function(code)();
  view.unmount();
}

afterEach(() => {
  window.history.replaceState({}, "", "/");
  vi.unstubAllGlobals();
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.removeAttribute("data-skin");
});

// The upstream palettes keep their own classes under the deeptutor skin; the
// Clarity default (light/dark only) has its own block at the end.
function withDeeptutorSkin() {
  beforeEach(() => {
    localStorage.setItem(SKIN_STORAGE_KEY, "deeptutor");
  });
}

const html = () => document.documentElement;

describe("system theme follows the OS", () => {
  withDeeptutorSkin();
  it("does not persist the first-visit fallback and updates when the OS scheme changes", () => {
    const media = installColorScheme(false);

    expect(initializeTheme()).toBe("snow");
    expect(document.documentElement.classList.contains("theme-snow")).toBe(true);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();

    media.setDark(true);

    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(document.documentElement.classList.contains("theme-snow")).toBe(false);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
  });

  it("keeps an explicit theme when the OS scheme changes", () => {
    const media = installColorScheme(true);

    // Subscribe first, the way the app shell does, then pick a palette.
    // setTheme alone never attaches a listener, so this is what proves detach.
    initializeTheme();
    expect(media.listenerCount()).toBe(1);
    setTheme("glass");
    expect(media.listenerCount()).toBe(0);

    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("glass");
    expect(document.documentElement.classList.contains("theme-glass")).toBe(true);

    media.setDark(false);

    expect(document.documentElement.classList.contains("theme-glass")).toBe(true);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("glass");
  });

  it("stores an explicit system choice without freezing the resolved palette", () => {
    const media = installColorScheme(true);

    setTheme("system");

    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("system");
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(document.documentElement.classList.contains("theme-snow")).toBe(false);

    media.setDark(false);

    expect(document.documentElement.classList.contains("theme-snow")).toBe(true);
    expect(document.documentElement.classList.contains("dark")).toBe(false);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("system");
  });

  it("reloads a stored system preference without rewriting the resolved palette", () => {
    const media = installColorScheme(false);
    localStorage.setItem(THEME_STORAGE_KEY, "system");

    expect(initializeTheme()).toBe("snow");
    expect(document.documentElement.classList.contains("theme-snow")).toBe(true);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("system");

    media.setDark(true);

    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("system");
  });
});

describe("theme script before hydration", () => {
  withDeeptutorSkin();
  it("paints the OS theme without writing the fallback into localStorage", () => {
    installColorScheme(true);

    runThemeScript();

    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(document.documentElement.classList.contains("theme-snow")).toBe(false);
  });

  it("paints a stored system preference from the OS without overwriting it", () => {
    installColorScheme(false);
    localStorage.setItem(THEME_STORAGE_KEY, "system");

    runThemeScript();

    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("system");
    expect(document.documentElement.classList.contains("theme-snow")).toBe(true);
    expect(document.documentElement.classList.contains("dark")).toBe(false);
  });

  it("still paints an explicit stored theme", () => {
    installColorScheme(true);
    localStorage.setItem(THEME_STORAGE_KEY, "glass");

    runThemeScript();

    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("glass");
    expect(document.documentElement.classList.contains("theme-glass")).toBe(true);
    expect(document.documentElement.classList.contains("dark")).toBe(true);
  });

  it("forces signed-out pages to Clarity and follows a stored palette's OS changes", () => {
    const media = installColorScheme(false);
    localStorage.setItem(SKIN_STORAGE_KEY, "deeptutor");
    localStorage.setItem(THEME_STORAGE_KEY, "light");
    window.history.replaceState({}, "", "/login");

    runThemeScript();

    expect(html().getAttribute("data-skin")).toBe("clarity");
    expect(html().className).toBe("");
    expect(localStorage.getItem(SKIN_STORAGE_KEY)).toBe("deeptutor");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");

    media.setDark(true);

    expect(html().className).toBe("dark");
  });

  it.each([
    ["light", ""],
    ["dark", "dark"],
    ["glass", "dark theme-glass"],
    ["snow", "theme-snow"],
  ])("leaves the signed-in %s palette alone after client navigation", (palette, classes) => {
    const media = installColorScheme(false);
    localStorage.setItem(THEME_STORAGE_KEY, palette);
    window.history.replaceState({}, "", "/login");
    runThemeScript();

    window.history.replaceState({}, "", "/chat");
    initializeTheme();
    expect(html().className).toBe(classes);

    media.setDark(true);
    expect(html().className).toBe(classes);
    media.setDark(false);
    expect(html().className).toBe(classes);
    expect(html().getAttribute("data-skin")).toBe("deeptutor");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe(palette);
  });

  it("keeps the stored palette on signed-in pages", () => {
    installColorScheme(true);
    localStorage.setItem(SKIN_STORAGE_KEY, "deeptutor");
    localStorage.setItem(THEME_STORAGE_KEY, "light");
    window.history.replaceState({}, "", "/chat");

    runThemeScript();

    expect(html().getAttribute("data-skin")).toBe("deeptutor");
    expect(html().className).toBe("");
  });
});

describe("signed-out runtime theme", () => {
  it("uses Clarity live without changing storage and restores the choice on chat", () => {
    const media = installColorScheme(false);
    localStorage.setItem(SKIN_STORAGE_KEY, "deeptutor");
    localStorage.setItem(THEME_STORAGE_KEY, "light");
    window.history.replaceState({}, "", "/login");

    expect(getStoredTheme()).toBeNull();
    expect(initializeTheme()).toBe("snow");
    expect(html().getAttribute("data-skin")).toBe("clarity");
    expect(html().className).toBe("");

    media.setDark(true);
    expect(html().getAttribute("data-skin")).toBe("clarity");
    expect(html().className).toBe("dark");
    media.setDark(false);
    expect(html().className).toBe("");
    expect(localStorage.getItem(SKIN_STORAGE_KEY)).toBe("deeptutor");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");

    window.history.replaceState({}, "", "/chat");
    expect(getStoredTheme()).toBe("light");
    expect(initializeTheme()).toBe("light");
    media.setDark(true);
    expect(html().getAttribute("data-skin")).toBe("deeptutor");
    expect(html().className).toBe("");
    expect(localStorage.getItem(SKIN_STORAGE_KEY)).toBe("deeptutor");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");
  });

  it.each(["/login/register", "/loginx"])("agrees with the script on path %s", (path) => {
    installColorScheme(true);
    localStorage.setItem(SKIN_STORAGE_KEY, "deeptutor");
    localStorage.setItem(THEME_STORAGE_KEY, "light");
    window.history.replaceState({}, "", path);
    const signedOut = path === "/login/register";

    runThemeScript();
    expect(html().getAttribute("data-skin")).toBe(signedOut ? "clarity" : "deeptutor");
    expect(html().className).toBe(signedOut ? "dark" : "");

    expect(initializeTheme()).toBe(signedOut ? "dark" : "light");
    expect(html().getAttribute("data-skin")).toBe(signedOut ? "clarity" : "deeptutor");
    expect(html().className).toBe(signedOut ? "dark" : "");
  });
});

describe("appearance settings", () => {
  it("shows the unified picker with no upstream System tile and migrates the OS-following state", async () => {
    // One list, exactly one selected tile. The upstream OS-following
    // preference has no tile, so the picker migrates it once on load.
    installColorScheme(true);
    localStorage.setItem(SKIN_STORAGE_KEY, "deeptutor");
    localStorage.setItem(THEME_STORAGE_KEY, "system");

    await showAppearance();

    const group = screen.getByRole("group", { name: "Theme" });
    expect(within(group).queryByRole("button", { name: "System" })).toBeNull();
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
    expect(within(group).getAllByRole("button", { pressed: true })).toHaveLength(1);
    expect(within(group).getByRole("button", { name: "Dark" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("starts the live system listener from the app shell", async () => {
    const media = installColorScheme(false);
    localStorage.setItem(SKIN_STORAGE_KEY, "deeptutor");
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(() =>
        Promise.resolve(
          new Response(JSON.stringify({ enabled: false, authenticated: false }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        ),
      );

    function ThemeProbe() {
      const { theme } = useAppShell();
      return <span data-testid="shell-theme">{theme}</span>;
    }

    try {
      const view = render(
        <AppShellProvider>
          <ThemeProbe />
        </AppShellProvider>,
      );

      expect(media.listenerCount()).toBe(1);
      expect(screen.getByTestId("shell-theme")).toHaveTextContent("snow");
      expect(html().classList.contains("theme-snow")).toBe(true);

      act(() => {
        media.setDark(true);
      });

      expect(screen.getByTestId("shell-theme")).toHaveTextContent("dark");
      expect(html().classList.contains("dark")).toBe(true);
      expect(html().classList.contains("theme-snow")).toBe(false);

      view.unmount();
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    } finally {
      fetchSpy.mockRestore();
    }
  });
});

describe("Clarity skin (the default)", () => {
  it("maps every palette onto light or dark only", () => {
    expect(paletteClasses("snow", "clarity")).toEqual([]);
    expect(paletteClasses("light", "clarity")).toEqual([]);
    expect(paletteClasses("dark", "clarity")).toEqual(["dark"]);
    expect(paletteClasses("glass", "clarity")).toEqual(["dark"]);
    expect(paletteClasses("glass", "deeptutor")).toEqual(["dark", "theme-glass"]);
    expect(paletteClasses("snow", "deeptutor")).toEqual(["theme-snow"]);
  });

  it("paints Clarity before hydration when nothing is stored, following the OS", () => {
    installColorScheme(true);
    runThemeScript();
    expect(html().getAttribute("data-skin")).toBe("clarity");
    expect(html().className).toBe("dark");
    expect(localStorage.getItem(SKIN_STORAGE_KEY)).toBeNull();
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();

    html().className = "";
    installColorScheme(false);
    runThemeScript();
    expect(html().getAttribute("data-skin")).toBe("clarity");
    expect(html().className).toBe("");
  });

  it("keeps a stored deeptutor skin and its palette classes", () => {
    installColorScheme(false);
    localStorage.setItem(SKIN_STORAGE_KEY, "deeptutor");
    localStorage.setItem(THEME_STORAGE_KEY, "glass");
    runThemeScript();
    expect(html().getAttribute("data-skin")).toBe("deeptutor");
    expect(html().classList.contains("theme-glass")).toBe(true);
  });

  it("script and runtime agree for every stored preference", () => {
    for (const skin of SKINS) {
      for (const theme of ["light", "snow", "dark", "glass", "system"]) {
        for (const clarity of ["system", "light", "dark", "bogus"]) {
          for (const dark of [false, true]) {
            installColorScheme(dark);
            localStorage.setItem(SKIN_STORAGE_KEY, skin);
            localStorage.setItem(THEME_STORAGE_KEY, theme);
            localStorage.setItem(CLARITY_APPEARANCE_STORAGE_KEY, clarity);
            localStorage.setItem(RADIX_APPEARANCE_STORAGE_KEY, clarity);
            html().className = "";
            runThemeScript();
            const painted = html().className;
            html().className = "";
            initializeTheme();
            expect(html().className, `${skin}/${theme}/${clarity}/${dark}`).toBe(painted);
            expect(html().getAttribute("data-skin")).toBe(skin);
          }
        }
      }
    }
  });

  it("Clarity's light/dark is its own key; the account palette does not drive it", () => {
    installColorScheme(false);
    localStorage.setItem(THEME_STORAGE_KEY, "glass");
    initializeTheme();
    expect(html().className).toBe("");
    setTheme("dark");
    expect(html().className).toBe("");
    setClarityAppearance("dark");
    expect(html().className).toBe("dark");
    expect(localStorage.getItem(CLARITY_APPEARANCE_STORAGE_KEY)).toBe("dark");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
  });

  it("a Cream user who tries Clarity light gets Cream back", () => {
    installColorScheme(true);
    localStorage.setItem(SKIN_STORAGE_KEY, "deeptutor");
    localStorage.setItem(THEME_STORAGE_KEY, "light");
    initializeTheme();
    expect(html().className).toBe("");
    setSkinPreference("clarity");
    setClarityAppearance("light");
    expect(html().className).toBe("");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");
    setSkinPreference("deeptutor");
    expect(html().getAttribute("data-skin")).toBe("deeptutor");
    expect(html().className).toBe("");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");
  });

  it("switching skin repaints from that skin's own preference", () => {
    installColorScheme(false);
    localStorage.setItem(THEME_STORAGE_KEY, "glass");
    initializeTheme();
    expect(html().className).toBe("");
    setSkinPreference("deeptutor");
    expect(localStorage.getItem(SKIN_STORAGE_KEY)).toBe("deeptutor");
    expect(html().getAttribute("data-skin")).toBe("deeptutor");
    expect(html().classList.contains("theme-glass")).toBe(true);
    setSkinPreference("clarity");
    expect(html().className).toBe("");
  });

  it("follows live OS changes under Clarity without the snow class", () => {
    const media = installColorScheme(false);
    localStorage.setItem(THEME_STORAGE_KEY, "light");
    initializeTheme();
    expect(html().className).toBe("");
    media.setDark(true);
    expect(html().className).toBe("dark");
    media.setDark(false);
    expect(html().className).toBe("");
  });
});

describe("Radix skin", () => {
  it("keeps all three skins' choices across switching and follows live OS changes", () => {
    const media = installColorScheme(false);
    localStorage.setItem(THEME_STORAGE_KEY, "glass");
    localStorage.setItem(CLARITY_APPEARANCE_STORAGE_KEY, "dark");
    initializeTheme();
    setSkinPreference("radix");
    expect(html().className).toBe("");
    media.setDark(true);
    expect(html().className).toBe("dark");
    setClarityAppearance("light", "radix");
    expect(html().className).toBe("");
    setSkinPreference("clarity");
    expect(html().className).toBe("dark");
    setSkinPreference("deeptutor");
    expect(html().className).toBe("dark theme-glass");
    setSkinPreference("radix");
    expect(html().className).toBe("");
    expect(localStorage.getItem(RADIX_APPEARANCE_STORAGE_KEY)).toBe("light");
    expect(localStorage.getItem(CLARITY_APPEARANCE_STORAGE_KEY)).toBe("dark");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("glass");
  });

  it("selects Radix light, dark and system from Appearance with exactly one selected tile", async () => {
    const media = installColorScheme(false);
    initializeTheme();
    await showAppearance();
    const group = screen.getByRole("group", { name: "Theme" });
    for (const [label, mode] of [
      ["Radix Slate + Blue light", "light"],
      ["Radix Slate + Blue dark", "dark"],
      ["Radix Slate + Blue", "system"],
    ]) {
      fireEvent.click(within(group).getByRole("button", { name: label }));
      expect(localStorage.getItem(SKIN_STORAGE_KEY)).toBe("radix");
      expect(localStorage.getItem(RADIX_APPEARANCE_STORAGE_KEY)).toBe(mode);
      expect(within(group).getAllByRole("button", { pressed: true })).toHaveLength(1);
      expect(within(group).getByRole("button", { name: label })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      expect(html().className).toBe(mode === "dark" ? "dark" : "");
    }
    act(() => media.setDark(true));
    expect(html().className).toBe("dark");
  });

  it("repaints the selected tile and document after another tab changes Radix appearance", async () => {
    installColorScheme(false);
    setSkinPreference("radix");
    await showAppearance();
    act(() => {
      localStorage.setItem(RADIX_APPEARANCE_STORAGE_KEY, "dark");
      window.dispatchEvent(new StorageEvent("storage", { key: RADIX_APPEARANCE_STORAGE_KEY }));
    });
    expect(html().className).toBe("dark");
    expect(screen.getByRole("button", { name: "Radix Slate + Blue dark" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
});
