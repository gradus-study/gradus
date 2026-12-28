// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor, within, type RenderResult } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import ProfilePage from "@/app/(utility)/profile/page";
import { AccountMenu } from "@/features/ui-layout/tm/AccountMenu";
import AdminUsersPage from "@/app/(admin)/admin/users/page";
import { invalidateAuthStatusCache } from "@/lib/auth";

initI18n("en");

// The real profile-api and auth cache run against a fake backend, so the
// save → cache patch → sidebar refresh chain is exercised end to end.
const backend = vi.hoisted(() => ({
  displayName: null as string | null,
  putFailure: null as number | null,
  role: "user",
  users: [] as Record<string, unknown>[],
}));

// Next's router is a stable object; the admin page's mount effect depends on
// it, so the mock must be stable too.
const router = vi.hoisted(() => ({
  push: vi.fn(),
  replace: vi.fn(),
  refresh: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => router,
  usePathname: () => "/profile",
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

vi.mock("@/core/http/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/core/http/client")>()),
  apiFetch: async (url: string, init?: RequestInit) => {
    if (url.includes("/api/auth/profile/display-name")) {
      if (backend.putFailure !== null) {
        return {
          ok: false,
          status: backend.putFailure,
          json: async () => ({ detail: "raw backend detail" }),
        };
      }
      const body = JSON.parse(String(init?.body ?? "{}")) as {
        display_name: string;
      };
      backend.displayName = body.display_name.trim() || null;
      return {
        ok: true,
        status: 200,
        json: async () => ({ ok: true, display_name: backend.displayName }),
      };
    }
    if (url.includes("/api/auth/profile")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          id: "u1",
          username: "learner",
          role: backend.role,
          created_at: "2026-01-01T00:00:00Z",
          avatar: "",
          can_change_password: true,
          must_change_password: false,
          display_name: backend.displayName,
        }),
      };
    }
    if (url.includes("/api/auth/status")) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          enabled: true,
          authenticated: true,
          user_id: "u1",
          username: "learner",
          role: backend.role,
          avatar: "",
          display_name: backend.displayName,
        }),
      };
    }
    throw new Error(`unexpected request: ${url}`);
  },
}));

vi.mock("@/lib/admin-api", () => ({
  listUsers: async () => [...backend.users],
  deleteUser: vi.fn(),
  deleteUsers: vi.fn(),
  setUserRole: vi.fn(),
  createUser: vi.fn(),
  importUsers: vi.fn(),
  resetUserPassword: vi.fn(),
}));

beforeEach(() => {
  backend.displayName = null;
  backend.putFailure = null;
  backend.role = "user";
  backend.users = [];
  invalidateAuthStatusCache();
});

const accountArea = (container: HTMLElement) =>
  within(container.querySelector(".tm-account") as HTMLElement);

// The shells and the admin page resolve auth state in mount effects; the
// async act flush settles those updates inside act (strict test setup).
async function renderUi(ui: React.ReactElement): Promise<RenderResult> {
  let result!: RenderResult;
  await act(async () => {
    result = render(ui);
  });
  return result;
}

// The display name is edited inline from the header pencil button now.
async function openDisplayNameEdit() {
  fireEvent.click(
    await screen.findByRole("button", { name: "Change display name" }),
  );
  return screen.findByLabelText("Display name");
}

describe("the display name in Profile", () => {
  it("shows the display name in the header, with the username as fallback", async () => {
    backend.displayName = "Ada L.";
    const first = await renderUi(<ProfilePage />);
    expect((await screen.findAllByText("Ada L.")).length).toBeGreaterThanOrEqual(1);
    first.unmount();

    backend.displayName = null;
    await renderUi(<ProfilePage />);
    // No display name: the header falls back to the login username.
    expect((await screen.findAllByText("learner")).length).toBeGreaterThanOrEqual(1);
  });

  it("saving updates the header and the sidebar name without a reload", async () => {
    const { container } = await renderUi(
      <>
        <ProfilePage />
        <AccountMenu />
      </>,
    );
    await waitFor(() =>
      expect(accountArea(container).getByText("learner")).toBeTruthy(),
    );

    const input = await openDisplayNameEdit();
    expect(input).toHaveAttribute("maxlength", "40");
    fireEvent.change(input, { target: { value: "李雷" } });
    fireEvent.keyDown(input, { key: "Enter" });

    // The header shows the new name…
    await waitFor(() =>
      expect(screen.getAllByText("李雷").length).toBeGreaterThanOrEqual(1),
    );
    // …and the sidebar account area refreshes from the patched auth cache.
    await waitFor(() =>
      expect(accountArea(container).getByText("李雷")).toBeTruthy(),
    );
    expect(accountArea(container).queryByText("learner")).toBeNull();
  });

  it("clearing the name falls back to the username everywhere", async () => {
    backend.displayName = "李雷";
    const { container } = await renderUi(
      <>
        <ProfilePage />
        <AccountMenu />
      </>,
    );
    await waitFor(() =>
      expect(accountArea(container).getByText("李雷")).toBeTruthy(),
    );

    const input = await openDisplayNameEdit();
    expect(input).toHaveValue("李雷");
    fireEvent.change(input, { target: { value: "" } });
    fireEvent.keyDown(input, { key: "Enter" });

    await waitFor(() =>
      expect(accountArea(container).getByText("learner")).toBeTruthy(),
    );
    expect(screen.getAllByText("learner").length).toBeGreaterThanOrEqual(1);
  });

  it.each([
    [422, "Invalid display name"],
    [400, "Failed to update display name"],
    [404, "Account not found"],
    [500, "Failed to update display name"],
  ])("maps a %i failure to a translated message", async (status, message) => {
    backend.putFailure = status;
    await renderUi(<ProfilePage />);
    const input = await openDisplayNameEdit();
    fireEvent.change(input, { target: { value: "x" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(await screen.findByText(message)).toBeTruthy();
    expect(screen.queryByText("raw backend detail")).toBeNull();
    // The inline edit stays open so the user can correct the value.
    expect(screen.getByLabelText("Display name")).toBeTruthy();
  });

  it("keeps the login username in the profile header, not the sidebar", async () => {
    backend.displayName = "李雷";
    const { container } = await renderUi(
      <>
        <ProfilePage />
        <AccountMenu />
      </>,
    );
    await waitFor(() =>
      expect(accountArea(container).getByText("李雷")).toBeTruthy(),
    );
    // The username appears once, in the profile header beneath the name.
    const matches = screen.getAllByText("learner");
    expect(matches).toHaveLength(1);
    expect(accountArea(container).queryByText("learner")).toBeNull();
  });
});

describe("the admin user list", () => {
  beforeEach(() => {
    backend.role = "admin";
    backend.users = [
      {
        id: "u1",
        username: "learner",
        display_name: "李雷",
        role: "user",
        created_at: "2026-01-01T00:00:00Z",
      },
      {
        id: "u2",
        username: "bob",
        display_name: null,
        role: "user",
        created_at: "2026-01-02T00:00:00Z",
      },
    ];
  });

  it("shows the display name with the username kept as secondary text", async () => {
    await renderUi(<AdminUsersPage />);
    expect(await screen.findByText("李雷")).toBeTruthy();
    // The login name stays visible so admins can tell accounts apart.
    expect(screen.getByText("learner")).toBeTruthy();
    // Without a display name the row shows the username once, no secondary.
    expect(screen.getAllByText("bob")).toHaveLength(1);
  });

  it("searches by either name", async () => {
    await renderUi(<AdminUsersPage />);
    await screen.findByText("李雷");
    const search = screen.getByRole("searchbox", { name: "Search users" });

    fireEvent.change(search, { target: { value: "李雷" } });
    expect(screen.queryByText("bob")).toBeNull();
    expect(screen.getByText("learner")).toBeTruthy();

    fireEvent.change(search, { target: { value: "bob" } });
    expect(screen.queryByText("李雷")).toBeNull();
    expect(screen.getByText("bob")).toBeTruthy();
  });

  it("is embedded in the panel: no back link, no question-source button", async () => {
    await renderUi(<AdminUsersPage />);
    await screen.findByText("李雷");
    // The panel rail provides navigation; the page chrome is gone.
    expect(screen.queryByRole("link", { name: "Back" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Question sources" })).toBeNull();
    expect(screen.getByRole("heading", { name: "Users" })).toBeTruthy();
  });
});
