// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import AdminUsersPage from "@/app/(admin)/admin/users/page";
import UserDetailPage from "@/features/multi-user/components/UserDetailPage";
import AppearanceSettingsSection from "@/features/settings/sections/AppearanceSettingsSection";
import { SettingsProvider } from "@/features/settings/store/SettingsStore";
import { UiSettingsProvider } from "@/features/settings/store/UiSettingsProvider";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => router,
  usePathname: () => "/admin/users",
}));

vi.mock("next/dynamic", () => ({ default: () => () => <div data-testid="code-preview" /> }));

let users: Record<string, unknown>[] = [];
let resources: Record<string, unknown> | null = null;
let grant: Record<string, unknown> | null = null;
let role = "admin";
let username = "admin";
let failSetRole = false;
let grantFetch403 = false;
let calls: RecordedFetch[] = [];

beforeEach(() => {
  vi.clearAllMocks();
  invalidateAuthStatusCache();
  role = "admin";
  username = "admin";
  failSetRole = false;
  grantFetch403 = false;
  users = [
    { id: "u1", username: "learner", display_name: "李雷", role: "user", created_at: "2026-01-01T00:00:00Z", avatar: "" },
    { id: "u2", username: "bob", display_name: null, role: "user", created_at: "2026-01-02T00:00:00Z", avatar: "" },
    { id: "u3", username: "admin", display_name: null, role: "admin", created_at: "2026-01-03T00:00:00Z", avatar: "" },
  ];
  resources = {
    models: {
      llm: [
        {
          profile_id: "p1",
          name: "Provider 1",
          models: [
            { model_id: "m1", name: "Model 1", model: "m1" },
            { model_id: "m2", name: "Model 2", model: "m2" },
          ],
        },
      ],
    },
    knowledge_bases: [],
    skills: [{ name: "alpha" }, { name: "beta" }],
    tools: [{ name: "web_search" }, { name: "reason" }],
    mcp_tools: [{ name: "svc.tool", provider_id: "svc" }],
  };
  grant = {
    version: 2,
    user_id: "u1",
    models: { llm: [{ profile_id: "p1", model_ids: ["m1"], source: "admin" }] },
    knowledge_bases: [],
    skills: [],
    enabled_tools: null,
    mcp_tools: null,
    exec_enabled: null,
  };

  ({ calls } = stubFetch((req) => {
    if (req.pathname === "/api/auth/status") {
      return jsonResponse({ enabled: true, authenticated: true, role, username });
    }
    if (req.pathname === "/api/auth/users" && req.method === "GET") {
      return jsonResponse([...users]);
    }
    if (req.pathname === "/api/auth/users" && req.method === "POST") {
      return jsonResponse({ user_id: "u_new", username: "new", role: "user", is_admin: false });
    }
    if (req.pathname.match(/^\/api\/auth\/users\/[^/]+\/role$/) && req.method === "PUT") {
      if (failSetRole) {
        failSetRole = false;
        return jsonResponse({ detail: "role backend down" }, 500);
      }
      return jsonResponse({ ok: true });
    }
    if (req.pathname === "/api/multi-user/admin/resources" && req.method === "GET") {
      return jsonResponse(resources);
    }
    if (req.pathname.match(/^\/api\/multi-user\/users\/[^/]+\/grants$/)) {
      if (req.method === "GET") {
        if (grantFetch403) {
          grantFetch403 = false;
          return jsonResponse(
            { detail: "Admin users use the main workspace and cannot receive assignments." },
            403,
          );
        }
        return jsonResponse({
          grant: structuredClone(grant),
          uses_default_grant: false,
        });
      }
      if (req.method === "PUT") {
        const body = req.json() as { grant: Record<string, unknown> };
        return jsonResponse({ grant: body.grant });
      }
      if (req.method === "DELETE") {
        return jsonResponse({
          grant: structuredClone(grant),
          uses_default_grant: true,
          removed: true,
        });
      }
    }
    if (req.pathname === "/api/settings" && req.method === "GET") {
      return jsonResponse({
        ui: {
          theme: "system",
          language: "en",
          response_language: "en",
          code_block_theme: "github-dark",
          code_block_show_line_numbers: false,
          code_block_wrap_long_lines: false,
          content_font_scale: 100,
          content_line_spacing: "normal",
        },
      });
    }
    return undefined;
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
    expect(screen.getAllByRole("button", { name: "More actions" })).toHaveLength(users.length);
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
    await waitFor(() =>
      expect(
        calls.some((c) => c.pathname === "/api/auth/users" && c.method === "POST"),
      ).toBe(true),
    );
    const createCall = calls.find(
      (c) => c.pathname === "/api/auth/users" && c.method === "POST",
    )!;
    expect(createCall.json()).toEqual({ username: "new", password: "password123" });
    await waitFor(() =>
      expect(
        calls.some(
          (c) => c.pathname === "/api/auth/users/new/role" && c.method === "PUT",
        ),
      ).toBe(true),
    );
    const roleCall = calls.find(
      (c) => c.pathname === "/api/auth/users/new/role" && c.method === "PUT",
    )!;
    expect(roleCall.json()).toEqual({ role: "admin" });
  });

  it("creates a regular user without calling set-role when User is chosen", async () => {
    await renderUi(<AdminUsersPage />);
    await screen.findByText("李雷");
    fireEvent.click(screen.getByRole("button", { name: "Add user" }));
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "new" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "password123" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() =>
      expect(
        calls.some((c) => c.pathname === "/api/auth/users" && c.method === "POST"),
      ).toBe(true),
    );
    expect(
      calls.some((c) => c.pathname.endsWith("/role") && c.method === "PUT"),
    ).toBe(false);
  });

  it("reports a set-role failure and leaves the account a regular user", async () => {
    failSetRole = true;
    await renderUi(<AdminUsersPage />);
    await screen.findByText("李雷");
    fireEvent.click(screen.getByRole("button", { name: "Add user" }));
    fireEvent.change(screen.getByLabelText("Username"), { target: { value: "new" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "password123" } });
    fireEvent.click(screen.getByRole("button", { name: "Administrator" }));
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await waitFor(() =>
      expect(
        calls.some((c) => c.pathname === "/api/auth/users" && c.method === "POST"),
      ).toBe(true),
    );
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
    expect(
      calls.some(
        (c) => c.pathname === "/api/multi-user/users/u1/grants" && c.method === "GET",
      ),
    ).toBe(true);
  });

  it("shows the localized workspace note for an admin account and never requests access", async () => {
    await renderUi(<UserDetailPage userId="u3" />);
    await screen.findByRole("heading", { name: "admin" });
    expect(
      screen.getByText(
        "Administrators use the main workspace; access permissions are not needed.",
      ),
    ).toBeTruthy();
    expect(
      calls.some((c) => c.pathname === "/api/multi-user/admin/resources"),
    ).toBe(false);
    expect(
      calls.some((c) => c.pathname.startsWith("/api/multi-user/users/")),
    ).toBe(false);
    expect(screen.queryByText("May create personal books")).toBeNull();
    expect(screen.queryByText("New shared books default to")).toBeNull();
    expect(screen.queryByText("Failed to load grants")).toBeNull();
  });

  it("uses the same note instead of the backend English when grants return 403", async () => {
    grantFetch403 = true;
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
    expect(
      calls.some((c) => c.pathname.endsWith("/role") && c.method === "PUT"),
    ).toBe(false);
    fireEvent.click(within(dialog).getByRole("button", { name: "Change" }));
    await waitFor(() =>
      expect(
        calls.some(
          (c) => c.pathname === "/api/auth/users/learner/role" && c.method === "PUT",
        ),
      ).toBe(true),
    );
    const roleCall = calls.find(
      (c) => c.pathname === "/api/auth/users/learner/role" && c.method === "PUT",
    )!;
    expect(roleCall.json()).toEqual({ role: "admin" });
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
    const saveCalls = () =>
      calls.filter(
        (c) => c.pathname === "/api/multi-user/users/u1/grants" && c.method === "PUT",
      );
    await waitFor(() => expect(saveCalls()).toHaveLength(1));
    const saved = (saveCalls()[0].json() as { grant: Record<string, unknown> }).grant;
    expect((saved.models as { llm: Array<{ model_ids: string[] }> }).llm[0].model_ids).toEqual(["m1", "m2"]);
    expect(saved.skills).toEqual([]);
    expect(saved.enabled_tools).toBeNull();
  });
});

describe("the appearance page", () => {
  it("has no explanatory caption under the title", async () => {
    await renderUi(
      <AppShellTestProvider>
        <SettingsProvider>
          <UiSettingsProvider>
            <AppearanceSettingsSection />
          </UiSettingsProvider>
        </SettingsProvider>
      </AppShellTestProvider>,
    );
    expect(screen.getByRole("heading", { name: "Appearance" })).toBeTruthy();
    expect(
      screen.queryByText(/Customize the visual theme, learning text, and code blocks/),
    ).toBeNull();
  });
});
