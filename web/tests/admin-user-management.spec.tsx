// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import AdminUsersPage from "@/app/(admin)/admin/users/page";
import UserDetailPage from "@/features/multi-user/components/UserDetailPage";
import AppearanceSettingsSection from "@/features/settings/sections/AppearanceSettingsSection";

initI18n("en");

const h = vi.hoisted(() => ({
  users: [] as Record<string, unknown>[],
  resources: null as Record<string, unknown> | null,
  grant: null as Record<string, unknown> | null,
  book: null as Record<string, unknown> | null,
  role: "admin",
  username: "admin",
}));

const spies = vi.hoisted(() => ({
  createUser: vi.fn(),
  setUserRole: vi.fn(),
  deleteUser: vi.fn(),
  deleteUsers: vi.fn(),
  importUsers: vi.fn(),
  resetUserPassword: vi.fn(),
  fetchAdminResources: vi.fn(),
  fetchUserGrant: vi.fn(),
  saveUserGrant: vi.fn(),
  fetchDefaultGrant: vi.fn(),
  saveDefaultGrant: vi.fn(),
  resetUserGrant: vi.fn(),


}));

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => router,
  usePathname: () => "/admin/users",
}));

vi.mock("next/link", () => ({
  default: ({ children, href, ...props }: { children: React.ReactNode; href: string; [key: string]: unknown }) => (
    <a href={href} {...props}>{children}</a>
  ),
}));

vi.mock("@/lib/auth", () => ({
  fetchAuthStatus: async () => ({ authenticated: true, role: h.role, username: h.username }),
  invalidateAuthStatusCache: vi.fn(),
}));

vi.mock("@/lib/admin-api", () => ({
  listUsers: async () => [...h.users],
  createUser: (...args: unknown[]) => spies.createUser(...args),
  setUserRole: (...args: unknown[]) => spies.setUserRole(...args),
  deleteUser: (...args: unknown[]) => spies.deleteUser(...args),
  deleteUsers: (...args: unknown[]) => spies.deleteUsers(...args),
  importUsers: (...args: unknown[]) => spies.importUsers(...args),
  resetUserPassword: (...args: unknown[]) => spies.resetUserPassword(...args),
}));

vi.mock("@/features/multi-user/api", () => ({
  fetchAdminResources: (...args: unknown[]) => spies.fetchAdminResources(...args),
  fetchUserGrant: (...args: unknown[]) => spies.fetchUserGrant(...args),
  saveUserGrant: (...args: unknown[]) => spies.saveUserGrant(...args),
  fetchDefaultGrant: (...args: unknown[]) => spies.fetchDefaultGrant(...args),
  saveDefaultGrant: (...args: unknown[]) => spies.saveDefaultGrant(...args),
  resetUserGrant: (...args: unknown[]) => spies.resetUserGrant(...args),



}));



// The appearance section reads the UI settings slice; stub it for the caption test.
vi.mock("@/features/settings/store", () => ({
  useUiSettings: () => ({
    contentFontScale: 100,
    contentLineSpacing: "normal",
    updateContentFontScale: vi.fn(),
    updateContentLineSpacing: vi.fn(),
    resetLearningText: vi.fn(),
    codeBlockTheme: "oneDark",
    codeBlockShowLineNumbers: false,
    codeBlockWrapLongLines: false,
    updateCodeBlockTheme: vi.fn(),
    updateCodeBlockShowLineNumbers: vi.fn(),
    updateCodeBlockWrapLongLines: vi.fn(),
  }),
}));
vi.mock("next/dynamic", () => ({ default: () => () => <div data-testid="code-preview" /> }));

beforeEach(() => {
  vi.clearAllMocks();
  h.role = "admin";
  h.username = "admin";
  h.users = [
    { id: "u1", username: "learner", display_name: "李雷", role: "user", created_at: "2026-01-01T00:00:00Z", avatar: "" },
    { id: "u2", username: "bob", display_name: null, role: "user", created_at: "2026-01-02T00:00:00Z", avatar: "" },
    { id: "u3", username: "admin", display_name: null, role: "admin", created_at: "2026-01-03T00:00:00Z", avatar: "" },
  ];
  h.resources = {
    models: { llm: [{ profile_id: "p1", name: "Provider 1", models: [
      { model_id: "m1", name: "Model 1", model: "m1" },
      { model_id: "m2", name: "Model 2", model: "m2" },
    ] }] },
    knowledge_bases: [],
    skills: [{ name: "alpha" }, { name: "beta" }],
    tools: [{ name: "web_search" }, { name: "reason" }],
    mcp_tools: [{ name: "svc.tool", provider_id: "svc" }],
  };
  h.grant = {
    version: 2,
    user_id: "u1",
    models: { llm: [{ profile_id: "p1", model_ids: ["m1"], source: "admin" }] },
    knowledge_bases: [],
    skills: [],
    enabled_tools: null,
    mcp_tools: null,
    exec_enabled: null,
  };
  h.book = { create: true, default: "none", books: {} };
  spies.createUser.mockResolvedValue({ user_id: "u_new", username: "new", role: "user", is_admin: false });
  spies.setUserRole.mockResolvedValue(undefined);
  spies.deleteUser.mockResolvedValue(undefined);
  spies.resetUserPassword.mockResolvedValue(undefined);
  spies.fetchAdminResources.mockImplementation(async () => h.resources);
  spies.fetchUserGrant.mockImplementation(async () => ({
    grant: structuredClone(h.grant),
    uses_default_grant: false,
  }));
  spies.saveUserGrant.mockImplementation(async (_id: string, grant: unknown) => grant);
  spies.fetchDefaultGrant.mockImplementation(async () => ({
    grant: structuredClone(h.grant),
    configured: false,
  }));
  spies.saveDefaultGrant.mockImplementation(async (grant: unknown) => ({
    grant,
    configured: true,
  }));
  spies.resetUserGrant.mockImplementation(async () => ({
    grant: structuredClone(h.grant),
    uses_default_grant: true,
    removed: true,
  }));
});

async function renderUi(ui: React.ReactElement) {
  let result!: ReturnType<typeof render>;
  await act(async () => {
    result = render(ui);
  });
  return result;
}

describe("the user list", () => {
  it("has no promote/demote button on rows and no footer line", async () => {
    await renderUi(<AdminUsersPage />);
    await screen.findByText("李雷");
    expect(screen.queryByRole("button", { name: /Promote to admin/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Demote to user/ })).toBeNull();
    expect(screen.queryByText("Gradus Admin · User Management")).toBeNull();
  });

  it("makes each row a link into the detail page", async () => {
    await renderUi(<AdminUsersPage />);
    await screen.findByText("李雷");
    const link = screen.getByRole("link", { name: "李雷 (learner)" });
    expect(link).toHaveAttribute("href", "/admin/users/u1");
  });

  it("shows Import users as a header button beside Add user, not in a ⋯ menu", async () => {
    await renderUi(<AdminUsersPage />);
    await screen.findByText("李雷");
    const importButton = screen.getByRole("button", { name: "Import users" });
    const addButton = screen.getByRole("button", { name: "Add user" });
    expect(importButton.parentElement).toBe(addButton.parentElement);
    // The only ⋯ menus left are the per-row ones.
    expect(screen.getAllByRole("button", { name: "More actions" })).toHaveLength(h.users.length);
    fireEvent.click(importButton);
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Import users" })).toBeInTheDocument();
  });

  it("creates an ordinary account then sets the admin role when Administrator is chosen", async () => {
    await renderUi(<AdminUsersPage />);
    await screen.findByText("李雷");
    fireEvent.click(screen.getByRole("button", { name: "Add user" }));
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "new" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "password123" } });
    fireEvent.click(screen.getByRole("button", { name: "Administrator" }));
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(spies.createUser).toHaveBeenCalledWith("new", "password123", ""));
    await waitFor(() => expect(spies.setUserRole).toHaveBeenCalledWith("new", "admin"));
  });

  it("creates a regular user without calling set-role when User is chosen", async () => {
    await renderUi(<AdminUsersPage />);
    await screen.findByText("李雷");
    fireEvent.click(screen.getByRole("button", { name: "Add user" }));
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "new" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "password123" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(spies.createUser).toHaveBeenCalled());
    expect(spies.setUserRole).not.toHaveBeenCalled();
  });

  it("reports a set-role failure and leaves the account a regular user", async () => {
    spies.setUserRole.mockRejectedValueOnce(new Error("role backend down"));
    await renderUi(<AdminUsersPage />);
    await screen.findByText("李雷");
    fireEvent.click(screen.getByRole("button", { name: "Add user" }));
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "new" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "password123" } });
    fireEvent.click(screen.getByRole("button", { name: "Administrator" }));
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() => expect(spies.createUser).toHaveBeenCalled());
    expect(await screen.findByText(/It remains a regular user/)).toBeTruthy();
  });
});

describe("the user detail page", () => {
  it("omits the learning policy, KB checkboxes, global save and ready status", async () => {
    await renderUi(<UserDetailPage userId="u1" />);
    await screen.findByText("李雷");
    expect(screen.queryByText("Learning policy")).toBeNull();
    expect(screen.queryByText("Knowledge")).toBeNull();
    expect(screen.queryByRole("button", { name: "Save assignments" })).toBeNull();
    expect(screen.queryByText("Ready")).toBeNull();
    // The five access rows and the account/books sections are present.
    expect(screen.getByRole("heading", { name: "Access" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Account" })).toBeTruthy();
    expect(spies.fetchUserGrant).toHaveBeenCalledWith("u1");
  });

  it("shows the localized workspace note for an admin account and never requests access", async () => {
    await renderUi(<UserDetailPage userId="u3" />);
    await screen.findByRole("heading", { name: "admin" });
    expect(
      screen.getByText(
        "Administrators use the main workspace; access permissions are not needed.",
      ),
    ).toBeTruthy();
    expect(spies.fetchAdminResources).not.toHaveBeenCalled();
    expect(spies.fetchUserGrant).not.toHaveBeenCalled();
    expect(screen.queryByText("May create personal books")).toBeNull();
    expect(screen.queryByText("New shared books default to")).toBeNull();
    expect(screen.queryByText("Failed to load grants")).toBeNull();
  });

  it("uses the same note instead of the backend English when grants return 403", async () => {
    spies.fetchUserGrant.mockRejectedValueOnce(
      Object.assign(
        new Error("Admin users use the main workspace and cannot receive assignments."),
        { status: 403 },
      ),
    );
    await renderUi(<UserDetailPage userId="u1" />);
    await screen.findByText("李雷");
    expect(
      await screen.findByText(
        "Administrators use the main workspace; access permissions are not needed.",
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/Admin users use the main workspace/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    expect(screen.queryByText("May create personal books")).toBeNull();
  });

  it("confirms before changing the role", async () => {
    await renderUi(<UserDetailPage userId="u1" />);
    await screen.findByText("李雷");
    const account = screen.getByRole("heading", { name: "Account" }).closest("section") as HTMLElement;
    fireEvent.click(within(account).getByRole("button", { name: "Change" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Change role",
    });
    expect(spies.setUserRole).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "Change" }));
    await waitFor(() => expect(spies.setUserRole).toHaveBeenCalledWith("learner", "admin"));
  });

  it("saves only the edited access section", async () => {
    await renderUi(<UserDetailPage userId="u1" />);
    await screen.findByText("李雷");
    const access = screen.getByRole("heading", { name: "Access" }).closest("section") as HTMLElement;
    // The first access row is Models.
    fireEvent.click(within(access).getAllByRole("button", { name: "Change" })[0]);
    const dialog = await screen.findByRole("dialog", { name: "Models" });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /Model 2/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(spies.saveUserGrant).toHaveBeenCalledTimes(1));
    const [, saved] = spies.saveUserGrant.mock.calls[0] as [string, Record<string, unknown>];
    expect((saved.models as { llm: Array<{ model_ids: string[] }> }).llm[0].model_ids).toEqual(["m1", "m2"]);
    expect(saved.skills).toEqual([]);
    expect(saved.enabled_tools).toBeNull();
  });


});

describe("the appearance page", () => {
  it("has no explanatory caption under the title", async () => {
    await renderUi(<AppearanceSettingsSection />);
    expect(screen.getByRole("heading", { name: "Appearance" })).toBeTruthy();
    expect(
      screen.queryByText(/Customize the visual theme, learning text, and code blocks/),
    ).toBeNull();
  });
});
