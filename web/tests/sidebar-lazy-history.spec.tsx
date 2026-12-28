// Modified by the Gradus project, 2026.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import AppShell from "@/components/layout/AppShell";
import { SidebarShell } from "@/components/sidebar/SidebarShell";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { invalidateClientCache } from "@/core/client-cache";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

const fixture = vi.hoisted(() => ({ push: vi.fn() }));

vi.mock("next/navigation", () => ({
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/co-writer",
  useRouter: () => ({ push: fixture.push }),
}));
vi.mock("next/image", () => ({ default: () => null }));

beforeEach(() => {
  fixture.push.mockReset();
  invalidateAuthStatusCache();
  invalidateClientCache("");
  window.history.replaceState({}, "", "/co-writer?dt_workspace=");
  stubFetch((request) => {
    if (request.pathname === "/api/auth/status") {
      return jsonResponse({ enabled: false, authenticated: false });
    }
    if (request.pathname === "/api/settings/workspace/registrations") {
      return jsonResponse({ workspaces: [] });
    }
    return undefined;
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

it("loads conversation history while navigation remains usable, then preserves session actions", async () => {
  const onSelect = vi.fn();
  const onRename = vi.fn();
  const onOrganize = vi.fn();
  const { container } = render(
    <AppShellTestProvider>
      <AppShell
        sidebar={
          <SidebarShell
            showSessions
            sessions={[
              {
                id: "session-1",
                session_id: "session-1",
                title: "Retained session",
                created_at: 1,
                updated_at: 1,
                message_count: 1,
                last_message: "Hello",
              },
            ]}
            onSelectSession={onSelect}
            onRenameSession={onRename}
            onDeleteSession={vi.fn()}
            onOrganizeSession={onOrganize}
          />
        }
      >
        <div />
      </AppShell>
    </AppShellTestProvider>,
  );
  expect(container.querySelector('[aria-busy="true"]')).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Notebook" })).toHaveAttribute(
    "href",
    "/co-writer",
  );

  const history = await screen.findByText("Retained session");
  const scroller = history.closest(".overflow-y-auto");
  expect(scroller).toContainElement(
    screen.getByRole("link", { name: "Notebook" }),
  );
  expect(scroller).not.toContainElement(
    screen.getByRole("tab", { name: "Home" }),
  );
  // Settings lives in the header's workspace menu, outside the history scroller.
  fireEvent.click(screen.getByRole("button", { name: /General workspace/ }));
  expect(scroller).not.toContainElement(
    screen.getByRole("menuitem", { name: "Settings" }),
  );

  const navToggle = screen.getByRole("button", { name: "Open navigation" });
  fireEvent.click(navToggle);
  expect(navToggle).toHaveAttribute("aria-expanded", "true");

  fireEvent.click(await screen.findByText("Retained session"));
  expect(onSelect).toHaveBeenCalledWith("session-1");
  expect(navToggle).toHaveAttribute("aria-expanded", "false");
  expect(container.querySelector('[aria-busy="true"]')).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Conversation actions" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Pin" }));
  expect(onOrganize).toHaveBeenCalledWith("session-1", { pinned: true });

  fireEvent.click(screen.getByRole("button", { name: "Conversation actions" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Rename chat" }));
  const input = screen.getByDisplayValue("Retained session");
  fireEvent.change(input, { target: { value: "Renamed session" } });
  await act(async () => {
    fireEvent.keyDown(input, { key: "Enter" });
  });
  expect(onRename).toHaveBeenCalledWith("session-1", "Renamed session");
});

it("keeps Home pinned even when a previous layout folded it into More", async () => {
  localStorage.setItem(
    "deeptutor.sidebar.navLayout",
    JSON.stringify({
      order: ["/calendar", "/chat", "/space"],
      collapsed: ["/chat"],
    }),
  );
  render(
    <AppShellTestProvider>
      <SidebarShell />
    </AppShellTestProvider>,
  );
  await act(async () => {});
  expect(screen.getAllByRole("tab", { name: "Home" })).toHaveLength(1);
  expect(screen.queryByRole("button", { name: "Arrange Home" })).toBeNull();
  fireEvent.click(screen.getByRole("link", { name: "New conversation" }));
  // The new chat stays in the tab's workspace (General here).
  expect(fixture.push).toHaveBeenCalledWith("/chat?dt_workspace=");
});

it("resizes with the keyboard, persists across mounts, and resets on double click", async () => {
  const first = render(
    <AppShellTestProvider>
      <SidebarShell />
    </AppShellTestProvider>,
  );
  await act(async () => {});
  const handle = screen.getByRole("separator", { name: "Resize sidebar" });
  fireEvent.keyDown(handle, { key: "ArrowRight" });
  expect(handle).toHaveAttribute("aria-valuenow", "282");
  expect(
    first.container
      .querySelector("aside")!
      .style.getPropertyValue("--sidebar-width"),
  ).toBe("282px");
  first.unmount();
  render(
    <AppShellTestProvider>
      <SidebarShell />
    </AppShellTestProvider>,
  );
  await act(async () => {});
  const restored = screen.getByRole("separator", { name: "Resize sidebar" });
  expect(restored).toHaveAttribute("aria-valuenow", "282");
  fireEvent.keyDown(restored, { key: "Home" });
  fireEvent.keyDown(restored, { key: "ArrowLeft" });
  expect(restored).toHaveAttribute("aria-valuenow", "220");
  fireEvent.keyDown(restored, { key: "End" });
  fireEvent.keyDown(restored, { key: "ArrowRight" });
  expect(restored.getAttribute("aria-valuenow")).toBe(
    restored.getAttribute("aria-valuemax"),
  );
  fireEvent.doubleClick(restored);
  expect(restored).toHaveAttribute("aria-valuenow", "272");
});
