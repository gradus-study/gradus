// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { SettingsAccessProvider } from "@/features/settings/navigation/SettingsAccessProvider";
import { resetLibraryProbeCache } from "@/features/settings/sections/library-availability";
import { SettingsProvider } from "@/features/settings/store/SettingsStore";
import SettingsMain from "@/components/settings/SettingsMain";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

const nav = vi.hoisted(() => ({
  pathname: "/settings/general",
  push: vi.fn(),
  replace: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  usePathname: () => nav.pathname,
  useRouter: () => ({ push: nav.push, replace: nav.replace }),
}));

type DeviceMode = "mobile" | "tablet" | "desktop";
let currentDevice: DeviceMode = "desktop";
const widthListeners: Array<{ query: string; listener: (event: MediaQueryListEvent) => void }> = [];

function matchesQuery(query: string): boolean {
  if (query.includes("max-width")) return currentDevice === "mobile";
  if (query.includes("min-width")) return currentDevice === "desktop";
  return false;
}

Object.defineProperty(window, "matchMedia", {
  configurable: true,
  value: (query: string) => {
    const isWidthQuery = query.includes("max-width") || query.includes("min-width");
    return {
      get matches() {
        return matchesQuery(query);
      },
      media: query,
      onchange: null,
      addListener: (cb: (event: MediaQueryListEvent) => void) => {
        if (isWidthQuery) widthListeners.push({ query, listener: cb });
      },
      removeListener: (cb: (event: MediaQueryListEvent) => void) => {
        const idx = widthListeners.findIndex((entry) => entry.listener === cb && entry.query === query);
        if (idx >= 0) widthListeners.splice(idx, 1);
      },
      addEventListener: (_event: string, cb: (event: MediaQueryListEvent) => void) => {
        if (isWidthQuery) widthListeners.push({ query, listener: cb });
      },
      removeEventListener: (_event: string, cb: (event: MediaQueryListEvent) => void) => {
        const idx = widthListeners.findIndex((entry) => entry.listener === cb && entry.query === query);
        if (idx >= 0) widthListeners.splice(idx, 1);
      },
      dispatchEvent: () => false,
    };
  },
});

function setDevice(next: DeviceMode) {
  currentDevice = next;
  for (const { query, listener } of [...widthListeners]) {
    listener({ matches: matchesQuery(query), media: query } as MediaQueryListEvent);
  }
}

const content = <div data-settings-page="general">General tab content</div>;

const priorScroll = Object.getOwnPropertyDescriptor(
  HTMLElement.prototype,
  "scrollTo",
);
beforeAll(() =>
  Object.defineProperty(HTMLElement.prototype, "scrollTo", {
    configurable: true,
    value: vi.fn(),
  }),
);
afterAll(() => {
  if (priorScroll)
    Object.defineProperty(HTMLElement.prototype, "scrollTo", priorScroll);
  else Reflect.deleteProperty(HTMLElement.prototype, "scrollTo");
});

beforeEach(() => {
  nav.pathname = "/settings/general";
  nav.push.mockReset();
  nav.replace.mockReset();
  setDevice("desktop");
  invalidateAuthStatusCache();
  resetLibraryProbeCache();
  stubFetch((req) => {
    if (req.pathname === "/api/auth/status") {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        role: "user",
        is_admin: false,
        user_id: "u1",
      });
    }
    if (req.pathname === "/api/settings/workspace/data/discover") {
      return jsonResponse({
        features: [
          { feature: "knowledge_bases", bytes: 1073741824, files: 3, error: "" },
        ],
      });
    }
    if (req.pathname === "/api/settings") {
      return jsonResponse({
        ui: {
          theme: "system",
          language: "en",
          response_language: "en",
          code_block_theme: "github-dark",
          code_block_show_line_numbers: false,
          code_block_wrap_long_lines: true,
          content_font_scale: 100,
          content_line_spacing: "normal",
        },
      });
    }
    return undefined;
  });
});

async function renderLayout() {
  const view = render(
    <AppShellTestProvider>
      <SettingsAccessProvider>
        <SettingsProvider>
          <SettingsMain>{content}</SettingsMain>
        </SettingsProvider>
      </SettingsAccessProvider>
    </AppShellTestProvider>,
  );
  await waitFor(() =>
    expect(screen.queryByText("Loading settings...")).toBeNull(),
  );
  await act(async () => {});
  return view;
}

describe("desktop (>=1024px)", () => {
  it("shows the rail beside a centred reading column, with the page title and a way back", async () => {
    const { container } = await renderLayout();
    expect(container.querySelector("[data-settings-rail]")).toBeTruthy();
    expect(container.querySelector("[data-settings-scroll]")).toBeTruthy();
    expect(screen.getByText("General tab content")).toBeTruthy();
    expect(screen.getByText("Settings")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Back to app" })).toBeTruthy();
    expect(container.querySelector("[data-settings-list]")).toBeNull();
    expect(screen.getByRole("tab", { name: "General" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const generalTab = screen.queryByRole("tab", { name: "General" });
    expect(generalTab).not.toBeNull();
    expect(generalTab?.getAttribute("title")).toBeNull();
    // Every tab shares the same column start; the Demo reading cap lives
    // inside the shared container so the title edge never moves.
    const pageContainer = container.querySelector("[data-page-container]");
    expect(pageContainer?.className).toContain("max-w-[1180px]");
    expect(pageContainer?.className).toContain("mx-auto");
    const column = container.querySelector("[data-settings-column]");
    expect(column?.className).toContain("max-w-[860px]");
    expect(column?.querySelector("[data-settings-page]")).toBeTruthy();
  });

  it("renders the first tab at /settings", async () => {
    nav.pathname = "/settings";
    const { container } = await renderLayout();
    expect(container.querySelector("[data-settings-scroll]")).toBeTruthy();
    expect(screen.getByText("General tab content")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "General" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("caps every user tab at the reading width (admin editors live in /admin)", async () => {
    nav.pathname = "/settings/appearance";
    const { container } = await renderLayout();
    const pageContainer = container.querySelector("[data-page-container]");
    expect(pageContainer?.className).toContain("max-w-[1180px]");
    expect(pageContainer?.className).toContain("mx-auto");
    const column = container.querySelector("[data-settings-column]");
    expect(column?.className).toContain("max-w-[860px]");
  });
});

describe("tablet (768-1023px)", () => {
  it("keeps a narrower icon rail with accessible labels and content filling the rest", async () => {
    setDevice("tablet");
    const { container } = await renderLayout();
    const rail = container.querySelector("[data-settings-rail]");
    expect(rail).toBeTruthy();
    expect(rail?.className).toContain("w-[68px]");
    expect(rail?.className).toContain("lg:w-[248px]");
    expect(container.querySelector("[data-settings-scroll]")).toBeTruthy();
    expect(container.querySelector("[data-settings-list]")).toBeNull();

    const general = screen.getByRole("tab", { name: "General" });
    expect(general).toHaveAttribute("aria-label", "General");
    const label = general.querySelector("span");
    expect(label?.className).toContain("hidden");
    expect(label?.className).toContain("lg:block");
  });

  it("carries the collapsed rail's hints in the shared Tooltip, never native title", async () => {
    setDevice("tablet");
    await renderLayout();
    for (const tab of screen.getAllByRole("tab")) {
      expect(tab.getAttribute("title")).toBeNull();
    }
    const general = screen.getByRole("tab", { name: "General" });
    const describedBy = general.getAttribute("aria-describedby");
    expect(describedBy).toBeTruthy();
    const hint = document.getElementById(describedBy!);
    expect(hint?.getAttribute("role")).toBe("tooltip");
    expect(hint?.textContent).toBe("General");
  });
});

describe("mobile (<768px)", () => {
  it("shows the tab list as the first screen at /settings", async () => {
    setDevice("mobile");
    nav.pathname = "/settings";
    const { container } = await renderLayout();
    expect(container.querySelector("[data-settings-list]")).toBeTruthy();
    expect(container.querySelector("[data-settings-rail]")).toBeNull();
    expect(container.querySelector("[data-settings-scroll]")).toBeNull();
    expect(screen.getByRole("heading", { name: "Settings" })).toBeTruthy();
    const appearance = screen.getByRole("tab", { name: "Appearance" });
    expect(appearance).toBeTruthy();
    expect(appearance.className).toContain("min-h-[44px]");
  });

  it("opens a tab from the list (list -> tab)", async () => {
    setDevice("mobile");
    nav.pathname = "/settings";
    await renderLayout();
    fireEvent.click(screen.getByRole("tab", { name: "Appearance" }));
    expect(nav.push).toHaveBeenCalledWith("/settings/appearance");
  });

  it("shows content with a back button to the list (tab -> back)", async () => {
    setDevice("mobile");
    nav.pathname = "/settings/appearance";
    const { container } = await renderLayout();
    expect(container.querySelector("[data-settings-scroll]")).toBeTruthy();
    expect(container.querySelector("[data-settings-list]")).toBeNull();
    const back = screen.getByRole("button", { name: "Back to settings" });
    expect(back.className).toContain("min-h-[44px]");
    fireEvent.click(back);
    expect(nav.push).toHaveBeenCalledWith("/settings");
  });

  it("guards against horizontal overflow", async () => {
    setDevice("mobile");
    nav.pathname = "/settings/appearance";
    const { container } = await renderLayout();
    expect(
      container.querySelector("[data-settings-scroll]")?.className,
    ).toContain("overflow-x-hidden");
    expect(
      container.querySelector("[data-settings-shell]")?.className,
    ).toContain("overflow-hidden");
  });
});
