// MIT-licensed project file (not derived from DeepTutor sources).
import "./fixtures/mock-academic-metadata";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import ThemeChoicePicker from "@/components/settings/ThemeChoicePicker";
import SettingsNav from "@/components/settings/SettingsNav";
import ArchiveSettingsSection from "@/features/settings/sections/ArchiveSettingsSection";
import {
  SETTINGS_TABS,
  resolveSettingsRoute,
} from "@/features/settings/navigation/settings-tabs";
import { resetLibraryProbeCache } from "@/features/settings/sections/library-availability";
import type { SessionSummary } from "@/lib/session-api";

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

// Tab semantics are viewport-independent; pin the device so the rail renders
// its desktop form here (the tablet Tooltip wrapper lives in settings-layout).
vi.mock("@/hooks/useDevice", () => ({
  useDevice: () => ({
    device: "desktop",
    isMobile: false,
    isTablet: false,
    isDesktop: true,
    isCompact: false,
  }),
}));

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

const discoverOk = {
  ok: true,
  status: 200,
  json: async () => ({
    features: [
      { feature: "knowledge_bases", bytes: 1073741824, files: 3, error: "" },
    ],
  }),
};

const archive = vi.hoisted(() => ({
  sessions: [] as SessionSummary[],
  list: vi.fn(),
  organize: vi.fn(),
  remove: vi.fn(),
  restoreCourse: vi.fn(),
}));

vi.mock("@/context/AppShellContext", () => ({
  useAppShell: () => ({ activeSessionId: null, setActiveSessionId: vi.fn() }),
}));

vi.mock("@/lib/session-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/session-api")>()),
  listAllSessions: (...args: unknown[]) => archive.list(...args),
  updateSessionOrganization: (...args: unknown[]) => archive.organize(...args),
  deleteSession: (...args: unknown[]) => archive.remove(...args),
}));

vi.mock("@/lib/learning-api", () => ({
  fetchMasteryTopicIndex: async () => [],
}));


vi.mock("@/lib/course-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/course-api")>()),
  listCourses: async () => ({
    courses: [
      {
        course_id: "geo",
        canonical_name: "Geometry course",
        discipline: "math",
        status: "archived",
        updated_at: 1,
      },
    ],
  }),
  restoreCourse: (...args: unknown[]) => archive.restoreCourse(...args),
}));

vi.mock("@/lib/course-map-api", () => ({
  EMPTY_COURSE_MAP: { courses: [], sessions: {} },
  fetchCourseMap: async () => ({ courses: [], sessions: {} }),
}));

vi.mock("@/lib/session-events", () => ({
  notifySessionsChanged: vi.fn(),
}));

beforeEach(() => {
  nav.pathname = "/settings/general";
  nav.push.mockReset();
  nav.replace.mockReset();
  access.resolved = true;
  access.hideAdminOnly = true;
  resetLibraryProbeCache();
  api.fetch.mockReset();
  api.fetch.mockImplementation(async () => discoverOk);
  archive.sessions = [
    {
      id: "archive-a",
      session_id: "archive-a",
      title: "Archived algebra",
      preferences: { archived: true },
      created_at: 1,
      updated_at: 1,
      message_count: 2,
      last_message: "",
    },
  ];
  archive.list.mockImplementation(async () => [...archive.sessions]);
  archive.organize.mockImplementation(async (id: string) => {
    archive.sessions = archive.sessions.map((row) =>
      row.session_id === id
        ? { ...row, preferences: { archived: false } }
        : row,
    );
  });
  archive.remove.mockReset();
  archive.restoreCourse.mockReset();
});

// The six user tabs, identical for every role.
const SHARED_LABELS = [
  "General",
  "Appearance",
  "Library",
  "Archive",
  "Extensions",
];

describe("the user settings rail", () => {
  it("renders the six tabs in order for students and navigates on click", async () => {
    render(<SettingsNav />);
    await screen.findByRole("tab", { name: "Library" });
    const tabs = screen.getAllByRole("tab");
    expect(tabs.map((tab) => tab.textContent)).toEqual([
      ...SHARED_LABELS,
      "About",
    ]);
    expect(tabs[0]).toHaveAttribute("aria-selected", "true");
    expect(tabs[1]).toHaveAttribute("tabindex", "-1");

    fireEvent.click(screen.getByRole("tab", { name: "Appearance" }));
    expect(nav.push).toHaveBeenCalledWith("/settings/appearance");
  });

  it("moves selection with arrows, Home and End", async () => {
    render(<SettingsNav />);
    await screen.findByRole("tab", { name: "Library" });
    const general = screen.getByRole("tab", { name: "General" });

    fireEvent.keyDown(general, { key: "ArrowDown" });
    expect(nav.push).toHaveBeenCalledWith("/settings/appearance");
    expect(screen.getByRole("tab", { name: "Appearance" })).toHaveFocus();

    fireEvent.keyDown(screen.getByRole("tab", { name: "Appearance" }), {
      key: "End",
    });
    expect(nav.push).toHaveBeenCalledWith("/settings/about");
    expect(screen.getByRole("tab", { name: "About" })).toHaveFocus();

    fireEvent.keyDown(screen.getByRole("tab", { name: "About" }), {
      key: "Home",
    });
    expect(nav.push).toHaveBeenCalledWith("/settings/general");
  });

  it("renders the same seven tabs for admins, with no admin block", async () => {
    access.hideAdminOnly = false;
    render(<SettingsNav />);
    await screen.findByRole("tab", { name: "Library" });
    const tabs = screen.getAllByRole("tab");
    expect(tabs.map((tab) => tab.textContent)).toEqual([
      ...SHARED_LABELS,
      "About",
    ]);
    // Admin configuration lives in the /admin panel, never in this rail.
    expect(screen.queryByRole("tab", { name: "Providers" })).toBeNull();
    expect(screen.queryByRole("tab", { name: "Models" })).toBeNull();
    expect(screen.queryByRole("tab", { name: "Users" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Users" })).toBeNull();
    expect(screen.queryByText("Admin")).toBeNull();
    expect(screen.queryByText("Models & services")).toBeNull();
    await act(async () => {});
  });

  it("hides the Library tab for any role with no rows", async () => {
    api.fetch.mockImplementation(async () => ({ ok: false, status: 403 }));
    const student = render(<SettingsNav />);
    await waitFor(() =>
      expect(screen.queryByRole("tab", { name: "Library" })).toBeNull(),
    );
    expect(screen.getByRole("tab", { name: "General" })).toBeTruthy();
    student.unmount();

    resetLibraryProbeCache();
    access.hideAdminOnly = false;
    const admin = render(<SettingsNav />);
    await waitFor(() =>
      expect(screen.queryByRole("tab", { name: "Library" })).toBeNull(),
    );
    admin.unmount();

    resetLibraryProbeCache();
    api.fetch.mockImplementation(async () => discoverOk);
    render(<SettingsNav />);
    expect(await screen.findByRole("tab", { name: "Library" })).toBeTruthy();
    await act(async () => {});
  });

  it("maps old section keys onto the user rail, the profile page and the admin panel", () => {
    expect(SETTINGS_TABS).toEqual([
      "general",
      "appearance",
      "kb",
      "archive",
      "ext",
      "about",
    ]);
    expect(resolveSettingsRoute("keys", access)).toEqual({
      tab: "general",
      redirectTo: "general",
    });
    // Appearance is a user tab for every role now.
    expect(resolveSettingsRoute("appearance", access)).toEqual({
      tab: "appearance",
    });
    expect(resolveSettingsRoute("learner-profile", access)).toEqual({
      tab: "general",
      unknown: true,
    });
    // The profile is its own page.
    expect(resolveSettingsRoute("profile", access)).toEqual({
      tab: "general",
      externalRedirectTo: "/profile",
    });
    expect(resolveSettingsRoute("memory", access)).toEqual({
      tab: "general",
      unknown: true,
    });
    // Admin configuration is closed to students.
    expect(resolveSettingsRoute("document-parsing", access)).toEqual({
      tab: "general",
      adminOnly: true,
    });
    expect(resolveSettingsRoute("tools", access)).toEqual({
      tab: "general",
      adminOnly: true,
    });
    expect(resolveSettingsRoute("llm", access).adminOnly).toBe(true);
    expect(resolveSettingsRoute("agent-codex", access).adminOnly).toBe(true);
  });

  it("redirects admins to the matching /admin panel page", () => {
    access.hideAdminOnly = false;
    expect(resolveSettingsRoute("connections", access)).toEqual({
      tab: "general",
      externalRedirectTo: "/admin/connections",
    });
    expect(resolveSettingsRoute("llm", access)).toEqual({
      tab: "general",
      externalRedirectTo: "/admin/llm",
    });
    expect(resolveSettingsRoute("document-parsing", access)).toEqual({
      tab: "general",
      externalRedirectTo: "/admin/document-parsing",
    });
    expect(resolveSettingsRoute("memory", access)).toEqual({
      tab: "general",
      unknown: true,
    });
    expect(resolveSettingsRoute("network", access)).toEqual({
      tab: "general",
      externalRedirectTo: "/admin/network",
    });
    // Aliases fold to the canonical panel key.
    expect(resolveSettingsRoute("tts", access).externalRedirectTo).toBe("/admin/voice");
    expect(resolveSettingsRoute("models", access).externalRedirectTo).toBe("/admin/llm");
  });

  it("selects the owning tab when a legacy deep link is opened", async () => {
    nav.pathname = "/settings/learner-profile";
    const first = render(<SettingsNav />);
    await screen.findByRole("tab", { name: "Library" });
    expect(screen.getByRole("tab", { name: "General" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    first.unmount();

    nav.pathname = "/settings/knowledge";
    render(<SettingsNav />);
    expect(await screen.findByRole("tab", { name: "Library" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await act(async () => {});
  });
});

describe("unified theme choice", () => {
  it("keeps exactly one selected tile and persists the choice in this browser", () => {
    render(<ThemeChoicePicker />);
    const pressed = () =>
      screen
        .getAllByRole("button")
        .filter((button) => button.getAttribute("aria-pressed") === "true");
    expect(pressed()).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Follow system" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    fireEvent.click(screen.getByRole("button", { name: "Cream" }));
    expect(localStorage.getItem("deeptutor-skin")).toBe("deeptutor");
    expect(localStorage.getItem("deeptutor-theme")).toBe("light");
    expect(pressed()).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Cream" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    fireEvent.click(screen.getByRole("button", { name: "Clarity dark" }));
    expect(localStorage.getItem("deeptutor-skin")).toBe("clarity");
    expect(localStorage.getItem("deeptutor-clarity-appearance")).toBe("dark");
    expect(document.documentElement).toHaveClass("dark");
    expect(pressed()).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: "Glass" }));
    expect(localStorage.getItem("deeptutor-theme")).toBe("glass");
    expect(document.documentElement).toHaveAttribute("data-skin", "deeptutor");
    expect(document.documentElement).toHaveClass("dark");
    expect(pressed()).toHaveLength(1);
  });

  it("migrates a missing upstream palette to the matching light tile once", () => {
    localStorage.setItem("deeptutor-skin", "deeptutor");
    render(<ThemeChoicePicker />);
    expect(localStorage.getItem("deeptutor-theme")).toBe("snow");
    const pressed = screen
      .getAllByRole("button")
      .filter((button) => button.getAttribute("aria-pressed") === "true");
    expect(pressed).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Snow" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("migrates the stored OS-following upstream skin to the dark tile on a dark system", () => {
    localStorage.setItem("deeptutor-skin", "deeptutor");
    localStorage.setItem("deeptutor-theme", "system");
    const original = window.matchMedia;
    Object.defineProperty(window, "matchMedia", {
      configurable: true,
      value: vi.fn((query: string) => ({
        matches: query.includes("dark"),
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(() => false),
      })),
    });

    render(<ThemeChoicePicker />);
    expect(localStorage.getItem("deeptutor-theme")).toBe("dark");
    const pressed = screen
      .getAllByRole("button")
      .filter((button) => button.getAttribute("aria-pressed") === "true");
    expect(pressed).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Dark" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    Object.defineProperty(window, "matchMedia", {
      configurable: true,
      value: original,
    });
  });

  it("never overwrites an explicit stored upstream palette", () => {
    localStorage.setItem("deeptutor-skin", "deeptutor");
    localStorage.setItem("deeptutor-theme", "glass");
    render(<ThemeChoicePicker />);
    expect(localStorage.getItem("deeptutor-theme")).toBe("glass");
    const pressed = screen
      .getAllByRole("button")
      .filter((button) => button.getAttribute("aria-pressed") === "true");
    expect(pressed).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Glass" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("leaves the upstream palette key alone under the Clarity skin", () => {
    localStorage.setItem("deeptutor-skin", "clarity");
    localStorage.setItem("deeptutor-clarity-appearance", "dark");
    localStorage.setItem("deeptutor-theme", "system");
    render(<ThemeChoicePicker />);
    expect(localStorage.getItem("deeptutor-theme")).toBe("system");
    expect(localStorage.getItem("deeptutor-clarity-appearance")).toBe("dark");
    expect(screen.getByRole("button", { name: "Clarity dark" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
});

describe("archived settings restore", () => {
  it("restores a chat through updateSessionOrganization and a course through restoreCourse", async () => {
    render(<ArchiveSettingsSection />);
    await screen.findByText("Archived algebra");
    expect(screen.getByText("Geometry course")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Restore" }));
    await waitFor(() =>
      expect(archive.organize).toHaveBeenCalledWith(
        "archive-a",
        { archived: false },
        "",
      ),
    );

    fireEvent.click(screen.getByRole("button", { name: "Restore course" }));
    await waitFor(() => expect(archive.restoreCourse).toHaveBeenCalledWith("geo"));
  });

  it("confirms permanent delete in a dialog and calls deleteSession", async () => {
    render(<ArchiveSettingsSection />);
    await screen.findByText("Archived algebra");

    fireEvent.click(
      screen.getByRole("button", {
        name: "Delete Archived algebra permanently",
      }),
    );
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toBeTruthy();
    expect(archive.remove).not.toHaveBeenCalled();

    fireEvent.click(
      within(dialog).getByRole("button", { name: "Delete permanently" }),
    );
    await waitFor(() =>
      expect(archive.remove).toHaveBeenCalledWith("archive-a", ""),
    );
  });
});
