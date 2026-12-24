// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import SettingsPageContent from "@/components/settings/SettingsPageContent";
import ShortcutHelpDialog from "@/components/common/ShortcutHelpDialog";
import { SETTINGS_TABS } from "@/features/settings/navigation/settings-tabs";
import { resetLibraryProbeCache } from "@/features/settings/sections/library-availability";

initI18n("en");

const nav = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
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

const access = vi.hoisted(() => ({
  resolved: true,
  hideAdminOnly: true,
}));

vi.mock("@/features/settings/navigation/SettingsAccessProvider", () => ({
  useSettingsAccess: () => access,
}));

vi.mock("@/features/settings/store/SettingsStore", () => ({
  useSettings: () => ({
    settingsLoading: false,
  }),
}));

vi.mock("@/features/settings/store", () => ({
  RESPONSE_LANGUAGE_OPTIONS: [{ value: "auto", label: "Auto" }],
  useUiSettings: () => ({
    language: "en",
    responseLanguage: "auto",
    updateLanguage: vi.fn(),
    updateResponseLanguage: vi.fn(),
  }),
}));

const api = vi.hoisted(() => ({ fetch: vi.fn() }));

vi.mock("@/lib/api", () => ({
  apiUrl: (path: string) => path,
  apiFetch: (...args: unknown[]) => api.fetch(...args),
}));

const discoverOk = {
  ok: true,
  status: 200,
  json: async () => ({
    features: [
      { feature: "knowledge_bases", bytes: 1073741824, files: 3, error: "" },
    ],
  }),
};

// The appearance page is a real user tab now; stub the heavy editor so the
// routing contract (which page mounts for which role) stays the assertion.
vi.mock("@/features/settings/sections/AppearanceSettingsSection", () => ({
  default: () => <div>Appearance settings</div>,
}));
vi.mock("@/features/settings/sections/models/LlmSettingsSection", () => ({
  default: () => <div>Language model settings</div>,
}));
vi.mock("@/features/settings/sections/DocumentParsingSettingsSection", () => ({
  default: () => <div>Document parsing settings</div>,
}));

vi.mock("@/lib/profile-api", () => ({
  getProfile: async () => ({
    id: "u1",
    username: "learner",
    avatar: "",
    role: "user",
    can_change_password: true,
    must_change_password: false,
  }),
  changeOwnPassword: vi.fn(),
  setOwnDisplayName: vi.fn(),
  DisplayNameError: class DisplayNameError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
  uploadAvatarImage: vi.fn(),
  removeAvatarImage: vi.fn(),
}));

vi.mock("@/hooks/useMcpServers", () => ({
  useMcpServers: () => ({
    servers: {},
    serverNames: [],
    loadError: null,
    saveError: null,
    saving: false,
    toggleEnabled: vi.fn(),
  }),
}));

vi.mock("@/lib/subagents-api", () => ({
  listSubagentConnections: async () => [],
}));

vi.mock("@/context/AppShellContext", () => ({
  useAppShell: () => ({ activeSessionId: null, setActiveSessionId: vi.fn() }),
}));

const archiveList = vi.hoisted(() => ({ list: vi.fn() }));

vi.mock("@/lib/session-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/session-api")>()),
  listAllSessions: (...args: unknown[]) => archiveList.list(...args),
  updateSessionOrganization: vi.fn(),
  deleteSession: vi.fn(),
}));

vi.mock("@/lib/learning-api", () => ({
  fetchMasteryTopicIndex: async () => [],
}));


vi.mock("@/lib/course-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/course-api")>()),
  listCourses: async () => ({ courses: [] }),
  restoreCourse: vi.fn(),
}));

vi.mock("@/lib/course-map-api", () => ({
  EMPTY_COURSE_MAP: { courses: [], sessions: {} },
  fetchCourseMap: async () => ({ courses: [], sessions: {} }),
}));

vi.mock("@/lib/session-events", () => ({
  notifySessionsChanged: vi.fn(),
}));

beforeEach(() => {
  nav.push.mockReset();
  nav.replace.mockReset();
  access.resolved = true;
  access.hideAdminOnly = true;
  resetLibraryProbeCache();
  api.fetch.mockReset();
  api.fetch.mockImplementation(async (url: string) =>
    url.includes("/document-parsing")
      ? {
          ok: true,
          status: 200,
          json: async () => ({
            engine: "text_only",
            engines: { text_only: {} },
            available_engines: [],
            readiness: {},
          }),
        }
      : discoverOk,
  );
  archiveList.list.mockReset();
  archiveList.list.mockImplementation(async () => []);
});

describe("legacy deep links resolve to the owning tab (student)", () => {
  it("renders the first tab (General) at the settings root", async () => {
    const { container } = render(<SettingsPageContent section="" />);
    await screen.findByText("Interface language");
    expect(container.querySelector("[data-settings-page]")).toHaveAttribute(
      "data-settings-page",
      "general",
    );
    expect(nav.replace).not.toHaveBeenCalled();
  });

  it("opens /settings/appearance as the Appearance tab for students", async () => {
    const { container } = render(<SettingsPageContent section="appearance" />);
    await screen.findByText("Appearance settings");
    expect(nav.replace).not.toHaveBeenCalled();
    expect(container.querySelector("[data-settings-page]")).toHaveAttribute(
      "data-settings-page",
      "appearance",
    );
  });

  it("opens /settings/knowledge under Library", async () => {
    render(<SettingsPageContent section="knowledge" />);
    await screen.findByText("Storage usage");
    expect(nav.replace).toHaveBeenCalledWith("/settings/kb", { scroll: false });
  });

  it("redirects /settings/profile to the profile page", async () => {
    render(<SettingsPageContent section="profile" />);
    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith("/profile", { scroll: false }),
    );
  });

  it("shows the unavailable state for /settings/document-parsing without calling its admin endpoint", async () => {
    render(<SettingsPageContent section="document-parsing" />);
    await screen.findByText("This settings page is unavailable.");
    expect(
      api.fetch.mock.calls.some((call) =>
        String(call[0]).includes("/api/settings/document-parsing"),
      ),
    ).toBe(false);
    expect(nav.replace).not.toHaveBeenCalled();
  });

  it("shows the unavailable state for an admin-only key", async () => {
    render(<SettingsPageContent section="llm" />);
    await screen.findByText("This settings page is unavailable.");
    expect(screen.queryByText("Interface language")).toBeNull();
    expect(nav.replace).not.toHaveBeenCalled();
  });

  it.each(["network", "status"])(
    "shows the unavailable state for /settings/%s without calling its admin endpoint",
    async (key) => {
      render(<SettingsPageContent section={key} />);
      await screen.findByText("This settings page is unavailable.");
      const called = api.fetch.mock.calls.map((call) => String(call[0]));
      expect(called.some((url) => url.includes("/api/settings/network"))).toBe(
        false,
      );
      expect(called.some((url) => url.includes("/api/system/runtime"))).toBe(
        false,
      );
      expect(called.some((url) => url.includes("/api/modules"))).toBe(false);
    },
  );

  it("routes the retired /settings/progress to the unavailable state", async () => {
    render(<SettingsPageContent section="progress" />);
    await screen.findByText("This settings page is unavailable.");
    expect(nav.replace).not.toHaveBeenCalled();
  });

  it("routes the retired /settings/keys to General", async () => {
    const { container } = render(<SettingsPageContent section="keys" />);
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
    ["student", true],
    ["admin", false],
  ] as const)("renders no first-run guide on General (%s)", async (_role, hideAdminOnly) => {
    access.hideAdminOnly = hideAdminOnly;
    render(<SettingsPageContent section="general" />);
    await screen.findByText("Interface language");
    expect(screen.queryByText("Set up chat first")).toBeNull();
    expect(screen.queryByText("Add more when you need it")).toBeNull();
  });

  it("returns to General when the Library tab has no rows for the role", async () => {
    api.fetch.mockImplementation(async () => ({ ok: false, status: 403 }));
    render(<SettingsPageContent section="kb" />);
    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith("/settings/general", {
        scroll: false,
      }),
    );
  });
});

describe("admin deep links redirect to the /admin panel", () => {
  beforeEach(() => {
    access.hideAdminOnly = false;
  });

  it.each([
    ["connections", "/admin/connections"],
    ["llm", "/admin/llm"],
    ["document-parsing", "/admin/document-parsing"],
    ["status", "/admin/status"],
    ["usage", "/admin/usage"],
  ])("redirects /settings/%s to %s", async (key, target) => {
    render(<SettingsPageContent section={key} />);
    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith(target, { scroll: false }),
    );
  });

  it("renders the same Archive page for admins as for students", async () => {
    const { container } = render(<SettingsPageContent section="archive" />);
    await screen.findByText("No archived content.");
    expect(container.querySelector("[data-settings-page]")).toHaveAttribute(
      "data-settings-page",
      "archive",
    );
  });

  it("renders the same Library rows for admins as for students", async () => {
    const admin = render(<SettingsPageContent section="kb" />);
    await screen.findByText("Storage usage");
    expect(screen.queryByText("Engine")).toBeNull();
    expect(screen.queryByText("Image description model")).toBeNull();
    expect(screen.queryByText("Document parsing settings")).toBeNull();
    admin.unmount();

    access.hideAdminOnly = true;
    resetLibraryProbeCache();
    render(<SettingsPageContent section="kb" />);
    await screen.findByText("Storage usage");
    expect(screen.queryByText("Engine")).toBeNull();
    expect(screen.queryByText("Document parsing settings")).toBeNull();
  });

  it("renders the Appearance tab for admins too", async () => {
    render(<SettingsPageContent section="appearance" />);
    await screen.findByText("Appearance settings");
    expect(nav.replace).not.toHaveBeenCalled();
  });
});

describe("the retired modern/classic layout switch is gone", () => {
  const markers: Record<string, string> = {
    general: "Interface language",
    appearance: "Appearance settings",
    personal: "Likes algebra",
    kb: "Storage usage",
    archive: "No archived content.",
    ext: "Agents",
    about: "Version",
  };

  it.each(SETTINGS_TABS.map((tab) => [tab, markers[tab]] as const))(
    "renders the %s tab without any layout switch",
    async (tab, marker) => {
      render(<SettingsPageContent section={tab} />);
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
    const { container } = render(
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
    render(<SettingsPageContent section="general" />);
    await screen.findByText("Interface language");
    expect(screen.queryByText("Theme")).toBeNull();
  });

});

describe("archive bulk controls render for every role", () => {
  const archivedSession = {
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
    ["student", true],
    ["admin", false],
  ] as const)(
    "shows search, select-all and delete-selected for %s",
    async (_role, hideAdminOnly) => {
      access.hideAdminOnly = hideAdminOnly;
      archiveList.list.mockImplementation(async () => [archivedSession]);
      render(<SettingsPageContent section="archive" />);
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
