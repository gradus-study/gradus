// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import SettingsMain from "@/components/settings/SettingsMain";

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

const device = vi.hoisted(() => ({
  device: "desktop",
  isMobile: false,
  isTablet: false,
  isDesktop: true,
  isCompact: false,
}));

vi.mock("@/hooks/useDevice", () => ({ useDevice: () => device }));

function setDevice(next: "mobile" | "tablet" | "desktop") {
  device.device = next;
  device.isMobile = next === "mobile";
  device.isTablet = next === "tablet";
  device.isDesktop = next === "desktop";
  device.isCompact = next !== "desktop";
}

const access = vi.hoisted(() => ({
  resolved: true,
  hideAdminOnly: true,
}));

vi.mock("@/features/settings/navigation/SettingsAccessProvider", () => ({
  useSettingsAccess: () => access,
}));

const api = vi.hoisted(() => ({ fetch: vi.fn() }));

vi.mock("@/lib/api", () => ({
  apiUrl: (path: string) => path,
  apiFetch: (...args: unknown[]) => api.fetch(...args),
}));

vi.mock("@/features/settings/store/SettingsStore", () => ({
  useSettings: () => ({
    setActiveSection: vi.fn(),
  }),
}));
vi.mock("@/components/settings/SettingsLoadStatusBanner", () => ({
  SettingsLoadStatusBanner: () => null,
}));
vi.mock("@/components/common/Modal", () => ({
  default: ({
    isOpen,
    children,
  }: {
    isOpen: boolean;
    children: React.ReactNode;
  }) => (isOpen ? <div role="dialog">{children}</div> : null),
}));

const content = <div data-settings-page="general">General tab content</div>;

// The Library storage probe resolves on a microtask; settle it inside act so
// the strict render setup does not see an out-of-act state update.
const settle = () => act(async () => {});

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
  access.resolved = true;
  access.hideAdminOnly = true;
  api.fetch.mockReset();
  api.fetch.mockImplementation(async () => ({
    ok: true,
    status: 200,
    json: async () => ({
      features: [
        { feature: "knowledge_bases", bytes: 1073741824, files: 3, error: "" },
      ],
    }),
  }));
});

describe("desktop (>=1024px)", () => {
  it("shows the rail beside a centred reading column, with the page title and a way back", async () => {
    const { container } = render(<SettingsMain>{content}</SettingsMain>);
    await settle();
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
    expect(
      screen.getByRole("tab", { name: "General" }).getAttribute("title"),
    ).toBeNull();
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
    const { container } = render(<SettingsMain>{content}</SettingsMain>);
    await settle();
    expect(container.querySelector("[data-settings-scroll]")).toBeTruthy();
    expect(screen.getByText("General tab content")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "General" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("caps every user tab at the reading width (admin editors live in /admin)", async () => {
    nav.pathname = "/settings/appearance";
    const { container } = render(<SettingsMain>{content}</SettingsMain>);
    await settle();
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
    const { container } = render(<SettingsMain>{content}</SettingsMain>);
    await settle();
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
    render(<SettingsMain>{content}</SettingsMain>);
    await settle();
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
    const { container } = render(<SettingsMain>{content}</SettingsMain>);
    await settle();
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
    render(<SettingsMain>{content}</SettingsMain>);
    await settle();
    fireEvent.click(screen.getByRole("tab", { name: "Appearance" }));
    expect(nav.push).toHaveBeenCalledWith("/settings/appearance");
  });

  it("shows content with a back button to the list (tab -> back)", async () => {
    setDevice("mobile");
    nav.pathname = "/settings/appearance";
    const { container } = render(<SettingsMain>{content}</SettingsMain>);
    await settle();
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
    const { container } = render(<SettingsMain>{content}</SettingsMain>);
    await settle();
    expect(
      container.querySelector("[data-settings-scroll]")?.className,
    ).toContain("overflow-x-hidden");
    expect(
      container.querySelector("[data-settings-shell]")?.className,
    ).toContain("overflow-hidden");
  });
});
