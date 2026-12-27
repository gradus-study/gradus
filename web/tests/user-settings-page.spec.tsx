// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { invalidateClientCache } from "@/core/client-cache";
import SettingsPageContent from "@/components/settings/SettingsPageContent";
import ShortcutHelpDialog from "@/components/common/ShortcutHelpDialog";
import { SettingsAccessProvider } from "@/features/settings/navigation/SettingsAccessProvider";
import { SETTINGS_TABS } from "@/features/settings/navigation/settings-tabs";
import { resetLibraryProbeCache } from "@/features/settings/sections/library-availability";
import { SettingsProvider } from "@/features/settings/store/SettingsStore";
import { UiSettingsProvider } from "@/features/settings/store/UiSettingsProvider";
import type { SessionSummary } from "@/lib/session-api";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

const nav = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: nav.push, replace: nav.replace }),
}));

// Render the real tab sections through React.lazy instead of Next's runtime
// loader, which needs the app-router context a unit test does not provide.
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

let role: "user" | "admin" = "user";
let discoverStatus = 200;
let archiveSessions: SessionSummary[] = [];
let calls: RecordedFetch[] = [];

const discoverPayload = {
  features: [
    { feature: "knowledge_bases", bytes: 1073741824, files: 3, error: "" },
  ],
};

function renderPage(ui: React.ReactElement) {
  return render(
    <AppShellTestProvider>
      <SettingsAccessProvider>
        <SettingsProvider>
          <UiSettingsProvider>{ui}</UiSettingsProvider>
        </SettingsProvider>
      </SettingsAccessProvider>
    </AppShellTestProvider>,
  );
}

beforeEach(() => {
  nav.push.mockReset();
  nav.replace.mockReset();
  role = "user";
  discoverStatus = 200;
  archiveSessions = [];
  invalidateAuthStatusCache();
  invalidateClientCache("sessions:");
  resetLibraryProbeCache();
  ({ calls } = stubFetch((req) => {
    if (req.pathname === "/api/auth/status") {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        role,
        is_admin: role === "admin",
        user_id: role === "admin" ? "u_admin" : "u_student",
      });
    }
    if (req.pathname === "/api/settings") {
      return jsonResponse({
        ui: {
          theme: "system",
          language: "en",
          response_language: "auto",
          code_block_theme: "github-dark",
          code_block_show_line_numbers: false,
          code_block_wrap_long_lines: true,
          content_font_scale: 100,
          content_line_spacing: "normal",
        },
      });
    }
    if (req.pathname === "/api/settings/workspace/data/discover") {
      return discoverStatus === 200
        ? jsonResponse(discoverPayload)
        : jsonResponse({ detail: "Forbidden" }, discoverStatus);
    }
    if (req.pathname === "/api/settings/document-parsing") {
      return jsonResponse({
        engine: "text_only",
        engines: { text_only: {} },
        available_engines: [],
        readiness: {},
      });
    }
    if (req.pathname === "/api/auth/profile") {
      return jsonResponse({
        id: "u1",
        username: "learner",
        avatar: "",
        role: "user",
        can_change_password: true,
        must_change_password: false,
      });
    }
    if (req.pathname === "/api/subagents/connections") {
      return jsonResponse({ connections: [] });
    }
    if (req.pathname === "/api/space/mcp") {
      return jsonResponse({
        servers: {},
        status: [],
        user: {
          servers: {},
          rejected: [],
          deployment_servers: [],
          max_servers: 20,
        },
      });
    }
    if (req.pathname === "/api/sessions" && req.method === "GET") {
      return jsonResponse({ sessions: [...archiveSessions] });
    }
    if (req.pathname === "/api/mastery-paths/topics/index") {
      return jsonResponse({ topics: [] });
    }
    if (req.pathname === "/api/courses") {
      return jsonResponse({ courses: [] });
    }
    if (req.pathname === "/api/courses/session-map") {
      return jsonResponse({ courses: [], sessions: {} });
    }
    return undefined;
  }));
});

describe("legacy deep links resolve to the owning tab (student)", () => {
  it("renders the first tab (General) at the settings root", async () => {
    const { container } = renderPage(<SettingsPageContent section="" />);
    await screen.findByText("Interface language");
    expect(container.querySelector("[data-settings-page]")).toHaveAttribute(
      "data-settings-page",
      "general",
    );
    expect(nav.replace).not.toHaveBeenCalled();
  });

  it("opens /settings/appearance as the Appearance tab for students", async () => {
    const { container } = renderPage(<SettingsPageContent section="appearance" />);
    await screen.findByRole("heading", { name: "Appearance" });
    expect(nav.replace).not.toHaveBeenCalled();
    expect(container.querySelector("[data-settings-page]")).toHaveAttribute(
      "data-settings-page",
      "appearance",
    );
  });

  it("opens /settings/knowledge under Library", async () => {
    renderPage(<SettingsPageContent section="knowledge" />);
    await screen.findByText("Storage usage");
    expect(nav.replace).toHaveBeenCalledWith("/settings/kb", { scroll: false });
  });

  it("redirects /settings/profile to the profile page", async () => {
    renderPage(<SettingsPageContent section="profile" />);
    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith("/profile", { scroll: false }),
    );
  });

  it("shows the unavailable state for /settings/document-parsing without calling its admin endpoint", async () => {
    renderPage(<SettingsPageContent section="document-parsing" />);
    await screen.findByText("This settings page is unavailable.");
    expect(
      calls.some((call) => call.pathname.includes("/api/settings/document-parsing")),
    ).toBe(false);
    expect(nav.replace).not.toHaveBeenCalled();
  });

  it("shows the unavailable state for an admin-only key", async () => {
    renderPage(<SettingsPageContent section="llm" />);
    await screen.findByText("This settings page is unavailable.");
    expect(screen.queryByText("Interface language")).toBeNull();
    expect(nav.replace).not.toHaveBeenCalled();
  });

  it.each(["network", "status"])(
    "shows the unavailable state for /settings/%s without calling its admin endpoint",
    async (key) => {
      renderPage(<SettingsPageContent section={key} />);
      await screen.findByText("This settings page is unavailable.");
      const paths = calls.map((call) => call.pathname);
      expect(paths.some((url) => url.includes("/api/settings/network"))).toBe(
        false,
      );
      expect(paths.some((url) => url.includes("/api/system/runtime"))).toBe(
        false,
      );
      expect(paths.some((url) => url.includes("/api/modules"))).toBe(false);
    },
  );

  it("routes the retired /settings/progress to the unavailable state", async () => {
    renderPage(<SettingsPageContent section="progress" />);
    await screen.findByText("This settings page is unavailable.");
    expect(nav.replace).not.toHaveBeenCalled();
  });

  it("routes the retired /settings/keys to General", async () => {
    const { container } = renderPage(<SettingsPageContent section="keys" />);
    await screen.findByText("Interface language");
    expect(nav.replace).toHaveBeenCalledWith("/settings/general", {
      scroll: false,
    });
    expect(container.querySelector("[data-settings-page]")).toHaveAttribute(
      "data-settings-page",
      "general",
    );
  });

  it.each([
    ["student", "user"],
    ["admin", "admin"],
  ] as const)("renders no first-run guide on General (%s)", async (_label, nextRole) => {
    role = nextRole;
    renderPage(<SettingsPageContent section="general" />);
    await screen.findByText("Interface language");
    expect(screen.queryByText("Set up chat first")).toBeNull();
    expect(screen.queryByText("Add more when you need it")).toBeNull();
  });

  it("returns to General when the Library tab has no rows for the role", async () => {
    discoverStatus = 403;
    renderPage(<SettingsPageContent section="kb" />);
    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith("/settings/general", {
        scroll: false,
      }),
    );
  });
});

describe("admin deep links redirect to the /admin panel", () => {
  beforeEach(() => {
    role = "admin";
  });

  it.each([
    ["connections", "/admin/connections"],
    ["llm", "/admin/llm"],
    ["document-parsing", "/admin/document-parsing"],
    ["status", "/admin/status"],
    ["usage", "/admin/usage"],
  ])("redirects /settings/%s to %s", async (key, target) => {
    renderPage(<SettingsPageContent section={key} />);
    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith(target, { scroll: false }),
    );
  });

  it("renders the same Archive page for admins as for students", async () => {
    const { container } = renderPage(<SettingsPageContent section="archive" />);
    await screen.findByText("No archived content.");
    expect(container.querySelector("[data-settings-page]")).toHaveAttribute(
      "data-settings-page",
      "archive",
    );
  });

  it("renders the same Library rows for admins as for students", async () => {
    const admin = renderPage(<SettingsPageContent section="kb" />);
    await screen.findByText("Storage usage");
    expect(screen.queryByText("Engine")).toBeNull();
    expect(screen.queryByText("Image description model")).toBeNull();
    expect(screen.queryByText("Document parsing settings")).toBeNull();
    admin.unmount();

    role = "user";
    invalidateAuthStatusCache();
    resetLibraryProbeCache();
    renderPage(<SettingsPageContent section="kb" />);
    await screen.findByText("Storage usage");
    expect(screen.queryByText("Engine")).toBeNull();
    expect(screen.queryByText("Document parsing settings")).toBeNull();
  });

  it("renders the Appearance tab for admins too", async () => {
    renderPage(<SettingsPageContent section="appearance" />);
    await screen.findByRole("heading", { name: "Appearance" });
    expect(nav.replace).not.toHaveBeenCalled();
  });
});

describe("the retired modern/classic layout switch is gone", () => {
  const markers: Record<string, string> = {
    general: "Interface language",
    appearance: "Theme",
    personal: "Likes algebra",
    kb: "Storage usage",
    archive: "No archived content.",
    ext: "Agents",
    about: "Version",
  };

  it.each(SETTINGS_TABS.map((tab) => [tab, markers[tab]] as const))(
    "renders the %s tab without any layout switch",
    async (tab, marker) => {
      renderPage(<SettingsPageContent section={tab} />);
      await screen.findByText(marker);
      expect(screen.getByRole("tabpanel")).toBeTruthy();
      expect(
        screen.queryByRole("button", { name: /modern|classic/i }),
      ).toBeNull();
      expect(screen.queryByRole("link", { name: /modern|classic/i })).toBeNull();
      expect(
        screen.queryByRole("combobox", { name: /layout/i }),
      ).toBeNull();
      expect(screen.queryByText("Layout")).toBeNull();
      expect(screen.queryByText(/^(modern|classic)$/i)).toBeNull();
    },
  );
});

describe("demo row details", () => {
  it("opens the shortcut help from General's View row, one kbd per combo", async () => {
    const { container } = renderPage(
      <>
        <SettingsPageContent section="general" />
        <ShortcutHelpDialog />
      </>,
    );
    await screen.findByText("Interface language");
    fireEvent.click(screen.getByRole("button", { name: "View" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Send")).toBeTruthy();
    const combos = Array.from(container.querySelectorAll("kbd")).map(
      (node) => node.textContent,
    );
    expect(combos).toEqual([
      "Ctrl / ⌘ K",
      "Ctrl / ⌘ F",
      "Ctrl / ⌘ ⇧ O",
      "Enter",
      "Shift Enter",
      "Esc",
    ]);
  });

  it("keeps the theme choice in Appearance, not General", async () => {
    renderPage(<SettingsPageContent section="general" />);
    await screen.findByText("Interface language");
    expect(screen.queryByText("Theme")).toBeNull();
  });
});

describe("archive bulk controls render for every role", () => {
  const archivedSession: SessionSummary = {
    id: "s_arch",
    session_id: "s_arch",
    title: "Archived algebra",
    created_at: 1,
    updated_at: 1,
    message_count: 2,
    last_message: "",
    preferences: { archived: true },
  };

  it.each([
    ["student", "user"],
    ["admin", "admin"],
  ] as const)(
    "shows search, select-all and delete-selected for %s",
    async (_label, nextRole) => {
      role = nextRole;
      archiveSessions = [archivedSession];
      renderPage(<SettingsPageContent section="archive" />);
      await screen.findByText("Archived algebra");
      expect(
        screen.getByRole("searchbox", { name: "Search archived chats" }),
      ).toBeTruthy();
      expect(screen.getByRole("checkbox", { name: "Select all" })).toBeTruthy();
      expect(
        screen.getByRole("button", { name: "Delete selected" }),
      ).toBeDisabled();
    },
  );
});
