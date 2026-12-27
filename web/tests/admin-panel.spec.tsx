// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { SettingsAccessProvider } from "@/features/settings/navigation/SettingsAccessProvider";
import {
  SettingsProvider,
  defaultCatalog,
} from "@/features/settings/store/SettingsStore";
import AdminPanelNav from "@/components/admin/AdminPanelNav";
import AdminPanelMain from "@/components/admin/AdminPanelMain";
import AdminPanelContent from "@/components/admin/AdminPanelContent";
import AdminEntry from "@/app/(admin)/admin/page";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

const nav = vi.hoisted(() => ({
  pathname: "/admin/users",
  push: vi.fn(),
  replace: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  usePathname: () => nav.pathname,
  useRouter: () => ({ push: nav.push, replace: nav.replace }),
}));

vi.mock("next/dynamic", async () => {
  const React = await import("react");
  return {
    default: (loader: () => Promise<{ default: React.ComponentType }>) => {
      const Lazy = React.lazy(loader);
      return function DynamicStub(props: Record<string, unknown>) {
        return (
          <React.Suspense fallback={null}>
            <Lazy {...props} />
          </React.Suspense>
        );
      };
    },
  };
});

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

let authStatus: {
  enabled: boolean;
  authenticated: boolean;
  role: string;
  is_admin?: boolean;
} = {
  enabled: true,
  authenticated: true,
  role: "admin",
  is_admin: true,
};

const settle = () => act(async () => {});

function renderWithProviders(ui: React.ReactElement) {
  return render(
    <AppShellTestProvider>
      <SettingsAccessProvider>
        <SettingsProvider>{ui}</SettingsProvider>
      </SettingsAccessProvider>
    </AppShellTestProvider>,
  );
}

beforeEach(() => {
  nav.pathname = "/admin/users";
  nav.push.mockReset();
  nav.replace.mockReset();
  setDevice("desktop");
  invalidateAuthStatusCache();
  authStatus = { enabled: true, authenticated: true, role: "admin", is_admin: true };
  stubFetch((req) => {
    if (req.pathname === "/api/auth/status") {
      return jsonResponse(authStatus);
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
        catalog: defaultCatalog(),
        providers: {
          llm: [],
          task: [],
          embedding: [],
          search: [],
          tts: [],
          stt: [],
        },
        connection_targets: [],
      });
    }
    return undefined;
  });
});

const RAIL_ORDER = [
  "Users",
  "Question sources",
  "Providers",
  "Models",
  "Task models",
  "Embedding models",
  "Search",
  "Voice",
  "Document Parsing",
  "Attachments",
  "Tools",
  "Capabilities",
  "Connected agents",
  "Workspace",
  "Data migration",
  "Usage statistics",
  "Network",
  "Runtime status",
];

describe("the admin panel rail", () => {
  it("lists the groups and members in their fixed order", async () => {
    render(<AdminPanelNav />);
    await settle();
    const tabs = screen.getAllByRole("tab");
    expect(tabs.map((tab) => tab.textContent)).toEqual(RAIL_ORDER);
    for (const heading of [
      "Users & content",
      "Models & services",
      "Learning & conversation",
      "Features & integrations",
      "System",
    ]) {
      expect(screen.getByText(heading).getAttribute("role")).toBe("presentation");
    }
    expect(screen.getByRole("tab", { name: "Users" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("navigates with arrows, Home and End, staying inside /admin", async () => {
    render(<AdminPanelNav />);
    await settle();
    fireEvent.keyDown(screen.getByRole("tab", { name: "Users" }), {
      key: "ArrowDown",
    });
    expect(nav.push).toHaveBeenCalledWith("/admin/question-sources");

    fireEvent.keyDown(screen.getByRole("tab", { name: "Users" }), { key: "End" });
    expect(nav.push).toHaveBeenCalledWith("/admin/status");

    fireEvent.keyDown(screen.getByRole("tab", { name: "Runtime status" }), {
      key: "Home",
    });
    expect(nav.push).toHaveBeenCalledWith("/admin/users");
    expect(nav.push).not.toHaveBeenCalledWith("/settings/general");
  });
});

describe("the admin panel shell gate", () => {
  it("renders the rail and content for admins", async () => {
    const { container } = renderWithProviders(
      <AdminPanelMain>
        <div>panel child</div>
      </AdminPanelMain>,
    );
    await screen.findByText("panel child");
    expect(container.querySelector("[data-admin-rail]")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Back to app" })).toBeTruthy();
    expect(screen.getAllByText("Admin panel").length).toBeGreaterThanOrEqual(1);
  });

  it("sends authenticated non-admins home", async () => {
    authStatus = { enabled: true, authenticated: true, role: "user" };
    renderWithProviders(
      <AdminPanelMain>
        <div>panel child</div>
      </AdminPanelMain>,
    );
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/"));
    expect(screen.queryByText("panel child")).toBeNull();
  });

  it("sends unauthenticated visitors to login", async () => {
    authStatus = { enabled: true, authenticated: false, role: "user" };
    renderWithProviders(
      <AdminPanelMain>
        <div>panel child</div>
      </AdminPanelMain>,
    );
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/login"));
  });
});

describe("the admin panel root", () => {
  it("lands on user management on desktop", async () => {
    render(<AdminEntry />);
    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith("/admin/users"),
    );
  });

  it("shows the tab list on mobile (the shell renders it)", async () => {
    setDevice("mobile");
    const { container } = render(<AdminEntry />);
    await settle();
    expect(nav.replace).not.toHaveBeenCalled();
    expect(container.firstChild).toBeNull();
  });
});

describe("admin panel page routing", () => {
  it("renders the model page at /admin/llm", async () => {
    const { container } = renderWithProviders(<AdminPanelContent section="llm" />);
    await screen.findByRole("heading", { name: "Models" });
    expect(container.querySelector("[data-admin-page]")).toHaveAttribute(
      "data-admin-page",
      "llm",
    );
  });

  it("folds the tts alias onto the voice page key", async () => {
    const { container } = renderWithProviders(<AdminPanelContent section="tts" />);
    await screen.findByRole("heading", { name: "Models" });
    expect(container.querySelector("[data-admin-page]")).toHaveAttribute(
      "data-admin-page",
      "voice",
    );
  });

  it("shows the unavailable state for an unknown key", async () => {
    renderWithProviders(<AdminPanelContent section="not-a-page" />);
    await screen.findByText("This settings page is unavailable.");
  });
});
