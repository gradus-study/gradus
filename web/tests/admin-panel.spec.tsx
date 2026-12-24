// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import AdminPanelNav from "@/components/admin/AdminPanelNav";
import AdminPanelMain from "@/components/admin/AdminPanelMain";
import AdminPanelContent from "@/components/admin/AdminPanelContent";
import AdminEntry from "@/app/(admin)/admin/page";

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

vi.mock("next/link", () => ({
  default: ({
    children,
    href,
    ...props
  }: {
    children: React.ReactNode;
    href: string;
    [key: string]: unknown;
  }) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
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

const device = vi.hoisted(() => ({
  device: "desktop",
  isMobile: false,
  isTablet: false,
  isDesktop: true,
  isCompact: false,
}));

vi.mock("@/hooks/useDevice", () => ({ useDevice: () => device }));

const access = vi.hoisted(() => ({
  resolved: true,
  hideAdminOnly: false,
}));

vi.mock("@/features/settings/navigation/SettingsAccessProvider", () => ({
  useSettingsAccess: () => access,
}));

vi.mock("@/features/settings/store/SettingsStore", () => ({
  useSettings: () => ({
    settingsLoading: false,
    setActiveSection: vi.fn(),
  }),
}));

vi.mock("@/components/settings/SettingsLoadStatusBanner", () => ({
  SettingsLoadStatusBanner: () => null,
}));
vi.mock("@/components/common/Modal", () => ({
  default: ({ isOpen, children }: { isOpen: boolean; children: React.ReactNode }) =>
    isOpen ? <div role="dialog">{children}</div> : null,
}));

const auth = vi.hoisted(() => ({
  status: { authenticated: true, role: "admin" } as {
    authenticated: boolean;
    role: string;
  } | null,
}));

vi.mock("@/lib/auth", () => ({
  fetchAuthStatus: async () => auth.status,
}));

// The configuration pages are heavy editors; stub them so the routing
// contract stays the assertion.
vi.mock("@/features/settings/sections/models/LlmSettingsSection", () => ({
  default: () => <div>Language model settings</div>,
}));
vi.mock("@/features/settings/sections/models/ConnectionsSettingsSection", () => ({
  default: () => <div>Providers settings</div>,
}));

const settle = () => act(async () => {});

beforeEach(() => {
  nav.pathname = "/admin/users";
  nav.push.mockReset();
  nav.replace.mockReset();
  device.device = "desktop";
  device.isMobile = false;
  device.isTablet = false;
  device.isDesktop = true;
  device.isCompact = false;
  auth.status = { authenticated: true, role: "admin" };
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
    const { container } = render(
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
    auth.status = { authenticated: true, role: "user" };
    render(
      <AdminPanelMain>
        <div>panel child</div>
      </AdminPanelMain>,
    );
    await waitFor(() => expect(nav.replace).toHaveBeenCalledWith("/"));
    expect(screen.queryByText("panel child")).toBeNull();
  });

  it("sends unauthenticated visitors to login", async () => {
    auth.status = { authenticated: false, role: "user" };
    render(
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
    device.device = "mobile";
    device.isMobile = true;
    device.isDesktop = false;
    device.isCompact = true;
    const { container } = render(<AdminEntry />);
    await settle();
    expect(nav.replace).not.toHaveBeenCalled();
    expect(container.firstChild).toBeNull();
  });
});

describe("admin panel page routing", () => {
  it("renders the model page at /admin/llm", async () => {
    const { container } = render(<AdminPanelContent section="llm" />);
    await screen.findByText("Language model settings");
    expect(container.querySelector("[data-admin-page]")).toHaveAttribute(
      "data-admin-page",
      "llm",
    );
  });

  it("folds the tts alias onto the voice page key", async () => {
    const { container } = render(<AdminPanelContent section="tts" />);
    await settle();
    expect(container.querySelector("[data-admin-page]")).toHaveAttribute(
      "data-admin-page",
      "voice",
    );
  });

  it("shows the unavailable state for an unknown key", async () => {
    render(<AdminPanelContent section="not-a-page" />);
    await screen.findByText("This settings page is unavailable.");
  });
});
