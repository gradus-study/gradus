// MIT-licensed project file (not derived from DeepTutor sources).
import "./fixtures/academic-metadata-loaded";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { invalidateClientCache } from "@/core/client-cache";
import ThemeChoicePicker from "@/components/settings/ThemeChoicePicker";
import SettingsNav from "@/components/settings/SettingsNav";
import ArchiveSettingsSection from "@/features/settings/sections/ArchiveSettingsSection";
import { SettingsAccessProvider } from "@/features/settings/navigation/SettingsAccessProvider";
import {
  SETTINGS_TABS,
  resolveSettingsRoute,
} from "@/features/settings/navigation/settings-tabs";
import { resetLibraryProbeCache } from "@/features/settings/sections/library-availability";
import type { SessionSummary } from "@/lib/session-api";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
  type RecordedFetch,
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

// Tab semantics are viewport-independent; pin matchMedia to desktop so the
// rail renders its desktop form here (the tablet Tooltip wrapper lives in settings-layout).
Object.defineProperty(window, "matchMedia", {
  configurable: true,
  value: (query: string) => ({
    matches: query.includes("min-width"),
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: () => false,
  }),
});

let role: "user" | "admin" = "user";
let discoverStatus = 200;
let sessions: SessionSummary[] = [];
let calls: RecordedFetch[] = [];

const discoverPayload = {
  features: [
    { feature: "knowledge_bases", bytes: 1073741824, files: 3, error: "" },
  ],
};

beforeEach(() => {
  nav.pathname = "/settings/general";
  nav.push.mockReset();
  nav.replace.mockReset();
  role = "user";
  discoverStatus = 200;
  invalidateAuthStatusCache();
  invalidateClientCache("sessions:");
  resetLibraryProbeCache();
  sessions = [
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
    if (req.pathname === "/api/settings/workspace/data/discover") {
      return discoverStatus === 200
        ? jsonResponse(discoverPayload)
        : jsonResponse({ detail: "Forbidden" }, discoverStatus);
    }
    if (req.pathname === "/api/sessions" && req.method === "GET") {
      return jsonResponse({ sessions: [...sessions] });
    }
    const orgMatch = req.pathname.match(/^\/api\/sessions\/([^/]+)\/organization$/);
    if (orgMatch && req.method === "PATCH") {
      const id = decodeURIComponent(orgMatch[1]);
      sessions = sessions.map((row) =>
        row.session_id === id
          ? { ...row, preferences: { archived: false } }
          : row,
      );
      return jsonResponse({ session: sessions.find((r) => r.session_id === id) });
    }
    const deleteMatch = req.pathname.match(/^\/api\/sessions\/([^/]+)$/);
    if (deleteMatch && req.method === "DELETE") {
      const id = decodeURIComponent(deleteMatch[1]);
      sessions = sessions.filter((row) => row.session_id !== id);
      return jsonResponse({ deleted: true });
    }
    if (req.pathname === "/api/mastery-paths/topics/index") {
      return jsonResponse({ topics: [] });
    }
    if (req.pathname === "/api/courses" && req.method === "GET") {
      return jsonResponse({
        courses: [
          {
            course_id: "geo",
            canonical_name: "Geometry course",
            discipline: "math",
            status: "archived",
            updated_at: 1,
          },
        ],
      });
    }
    if (req.pathname === "/api/courses/session-map") {
      return jsonResponse({ courses: [], sessions: {} });
    }
    const restoreMatch = req.pathname.match(/^\/api\/courses\/([^/]+)\/restore$/);
    if (restoreMatch && req.method === "POST") {
      return jsonResponse({ course: { course_id: decodeURIComponent(restoreMatch[1]) } });
    }
    return undefined;
  }));
});

function renderNav() {
  return render(
    <SettingsAccessProvider>
      <SettingsNav />
    </SettingsAccessProvider>,
  );
}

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
    renderNav();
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
    renderNav();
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
    role = "admin";
    renderNav();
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
    discoverStatus = 403;
    const student = renderNav();
    await waitFor(() =>
      expect(screen.queryByRole("tab", { name: "Library" })).toBeNull(),
    );
    expect(screen.getByRole("tab", { name: "General" })).toBeTruthy();
    student.unmount();

    resetLibraryProbeCache();
    invalidateAuthStatusCache();
    role = "admin";
    const admin = renderNav();
    await waitFor(() =>
      expect(screen.queryByRole("tab", { name: "Library" })).toBeNull(),
    );
    admin.unmount();

    resetLibraryProbeCache();
    invalidateAuthStatusCache();
    discoverStatus = 200;
    renderNav();
    expect(await screen.findByRole("tab", { name: "Library" })).toBeTruthy();
    await act(async () => {});
  });

  it("maps old section keys onto the user rail, the profile page and the admin panel", () => {
    const studentAccess = { resolved: true, hideAdminOnly: true };
    expect(SETTINGS_TABS).toEqual([
      "general",
      "appearance",
      "kb",
      "archive",
      "ext",
      "about",
    ]);
    expect(resolveSettingsRoute("keys", studentAccess)).toEqual({
      tab: "general",
      redirectTo: "general",
    });
    // Appearance is a user tab for every role now.
    expect(resolveSettingsRoute("appearance", studentAccess)).toEqual({
      tab: "appearance",
    });
    expect(resolveSettingsRoute("learner-profile", studentAccess)).toEqual({
      tab: "general",
      unknown: true,
    });
    // The profile is its own page.
    expect(resolveSettingsRoute("profile", studentAccess)).toEqual({
      tab: "general",
      externalRedirectTo: "/profile",
    });
    expect(resolveSettingsRoute("memory", studentAccess)).toEqual({
      tab: "general",
      unknown: true,
    });
    // Admin configuration is closed to students.
    expect(resolveSettingsRoute("document-parsing", studentAccess)).toEqual({
      tab: "general",
      adminOnly: true,
    });
    expect(resolveSettingsRoute("tools", studentAccess)).toEqual({
      tab: "general",
      adminOnly: true,
    });
    expect(resolveSettingsRoute("llm", studentAccess).adminOnly).toBe(true);
    expect(resolveSettingsRoute("agent-codex", studentAccess).adminOnly).toBe(true);
  });

  it("redirects admins to the matching /admin panel page", () => {
    const adminAccess = { resolved: true, hideAdminOnly: false };
    expect(resolveSettingsRoute("connections", adminAccess)).toEqual({
      tab: "general",
      externalRedirectTo: "/admin/connections",
    });
    expect(resolveSettingsRoute("llm", adminAccess)).toEqual({
      tab: "general",
      externalRedirectTo: "/admin/llm",
    });
    expect(resolveSettingsRoute("document-parsing", adminAccess)).toEqual({
      tab: "general",
      externalRedirectTo: "/admin/document-parsing",
    });
    expect(resolveSettingsRoute("memory", adminAccess)).toEqual({
      tab: "general",
      unknown: true,
    });
    expect(resolveSettingsRoute("network", adminAccess)).toEqual({
      tab: "general",
      externalRedirectTo: "/admin/network",
    });
    // Aliases fold to the canonical panel key.
    expect(resolveSettingsRoute("tts", adminAccess).externalRedirectTo).toBe("/admin/voice");
    expect(resolveSettingsRoute("models", adminAccess).externalRedirectTo).toBe("/admin/llm");
  });

  it("selects the owning tab when a legacy deep link is opened", async () => {
    nav.pathname = "/settings/learner-profile";
    const first = renderNav();
    await screen.findByRole("tab", { name: "Library" });
    expect(screen.getByRole("tab", { name: "General" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    first.unmount();

    nav.pathname = "/settings/knowledge";
    renderNav();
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
    render(
      <AppShellTestProvider>
        <ArchiveSettingsSection />
      </AppShellTestProvider>,
    );
    await screen.findByText("Archived algebra");
    expect(screen.getByText("Geometry course")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Restore" }));
    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            c.pathname === "/api/sessions/archive-a/organization" &&
            c.method === "PATCH",
        ),
      ).toBe(true),
    );
    const orgCall = calls.find(
      (c) =>
        c.pathname === "/api/sessions/archive-a/organization" &&
        c.method === "PATCH",
    )!;
    expect(orgCall.json()).toEqual({ archived: false });
    expect(orgCall.searchParams.get("dt_workspace")).toBe("");

    fireEvent.click(screen.getByRole("button", { name: "Restore course" }));
    await waitFor(() =>
      expect(
        calls.some(
          (c) => c.pathname === "/api/courses/geo/restore" && c.method === "POST",
        ),
      ).toBe(true),
    );
  });

  it("confirms permanent delete in a dialog and calls deleteSession", async () => {
    render(
      <AppShellTestProvider>
        <ArchiveSettingsSection />
      </AppShellTestProvider>,
    );
    await screen.findByText("Archived algebra");

    fireEvent.click(
      screen.getByRole("button", {
        name: "Delete Archived algebra permanently",
      }),
    );
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toBeTruthy();
    expect(
      calls.some(
        (c) => c.pathname === "/api/sessions/archive-a" && c.method === "DELETE",
      ),
    ).toBe(false);

    fireEvent.click(
      within(dialog).getByRole("button", { name: "Delete permanently" }),
    );
    await waitFor(() =>
      expect(
        calls.some(
          (c) => c.pathname === "/api/sessions/archive-a" && c.method === "DELETE",
        ),
      ).toBe(true),
    );
    const delCall = calls.find(
      (c) => c.pathname === "/api/sessions/archive-a" && c.method === "DELETE",
    )!;
    expect(delCall.searchParams.get("dt_workspace")).toBe("");
  });
});
