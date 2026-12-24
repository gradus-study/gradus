// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { DefaultGrantPage } from "@/features/multi-user/components/DefaultGrantPage";
import UserDetailPage from "@/features/multi-user/components/UserDetailPage";

initI18n("en");

const h = vi.hoisted(() => ({
  users: [] as Record<string, unknown>[],
  resources: null as Record<string, unknown> | null,
  grant: null as Record<string, unknown> | null,
  usesDefaultGrant: false,
}));

const spies = vi.hoisted(() => ({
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
  usePathname: () => "/admin/users/default-grant",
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

vi.mock("@/lib/auth", () => ({
  fetchAuthStatus: async () => ({ authenticated: true, role: "admin", username: "admin" }),
}));

vi.mock("@/lib/admin-api", () => ({
  listUsers: async () => [...h.users],
  createUser: vi.fn(),
  setUserRole: vi.fn(),
  deleteUser: vi.fn(),
  deleteUsers: vi.fn(),
  importUsers: vi.fn(),
  resetUserPassword: vi.fn(),
}));

vi.mock("@/features/multi-user/api", () => ({
  fetchAdminResources: (...args: unknown[]) => spies.fetchAdminResources(...args),
  fetchUserGrant: (...args: unknown[]) => spies.fetchUserGrant(...args),
  saveUserGrant: (...args: unknown[]) => spies.saveUserGrant(...args),
  fetchDefaultGrant: (...args: unknown[]) => spies.fetchDefaultGrant(...args),
  saveDefaultGrant: (...args: unknown[]) => spies.saveDefaultGrant(...args),
  resetUserGrant: (...args: unknown[]) => spies.resetUserGrant(...args),



}));



beforeEach(() => {
  vi.clearAllMocks();
  h.usesDefaultGrant = false;
  h.users = [
    {
      id: "u1",
      username: "learner",
      display_name: "李雷",
      role: "user",
      created_at: "2026-01-01T00:00:00Z",
      avatar: "",
    },
  ];
  h.resources = {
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
    skills: [{ name: "alpha" }],
    tools: [{ name: "web_search" }],
    mcp_tools: [],
  };
  h.grant = {
    version: 2,
    user_id: "__default__",
    models: { llm: [{ profile_id: "p1", model_ids: ["m1"], source: "admin" }] },
    knowledge_bases: [],
    skills: [],
    enabled_tools: null,
    mcp_tools: null,
    exec_enabled: null,
  };
  spies.fetchAdminResources.mockImplementation(async () => h.resources);
  spies.fetchUserGrant.mockImplementation(async () => ({
    grant: structuredClone(h.grant),
    uses_default_grant: h.usesDefaultGrant,
  }));
  spies.saveUserGrant.mockImplementation(async (_id: string, grant: unknown) => grant);
  spies.fetchDefaultGrant.mockImplementation(async () => ({
    grant: structuredClone(h.grant),
    configured: true,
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

describe("the default authorization page", () => {
  it("edits the system default grant through the shared access sections", async () => {
    await renderUi(<DefaultGrantPage />);
    expect(await screen.findByRole("heading", { name: "Default authorization" })).toBeTruthy();
    expect(spies.fetchDefaultGrant).toHaveBeenCalledTimes(1);

    const access = screen
      .getByRole("heading", { name: "Access" })
      .closest("section") as HTMLElement;
    fireEvent.click(within(access).getAllByRole("button", { name: "Change" })[0]);
    const dialog = await screen.findByRole("dialog", { name: "Models" });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /Model 2/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(spies.saveDefaultGrant).toHaveBeenCalledTimes(1));
    const [saved] = spies.saveDefaultGrant.mock.calls[0] as [Record<string, unknown>];
    expect((saved.models as { llm: Array<{ model_ids: string[] }> }).llm[0].model_ids).toEqual([
      "m1",
      "m2",
    ]);
    expect(saved.skills).toEqual([]);
  });

  it("shows the backend detail when saving a section fails, and falls back to i18n otherwise", async () => {
    spies.saveDefaultGrant.mockRejectedValueOnce(new Error("Raw backend validation detail"));
    await renderUi(<DefaultGrantPage />);
    const access = screen
      .getByRole("heading", { name: "Access" })
      .closest("section") as HTMLElement;
    fireEvent.click(within(access).getAllByRole("button", { name: "Change" })[0]);
    const dialog = await screen.findByRole("dialog", { name: "Models" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Raw backend validation detail",
    );

    spies.saveDefaultGrant.mockRejectedValueOnce("non-error failure");
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Failed to save");
  });

  it("shows an alert when the default authorization file on disk is malformed", async () => {
    spies.fetchDefaultGrant.mockResolvedValueOnce({
      grant: structuredClone(h.grant),
      configured: false,
      error: "malformed",
    });
    await renderUi(<DefaultGrantPage />);
    expect(
      await screen.findByText(
        "The stored default authorization file is malformed and is being ignored. Saving a new setting will replace it.",
      ),
    ).toBeTruthy();
  });
});

describe("the user access source", () => {
  it("shows that an account without its own file follows the default", async () => {
    h.usesDefaultGrant = true;
    await renderUi(<UserDetailPage userId="u1" />);
    expect(await screen.findByText("Following the default authorization")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Reset to default" })).toBeNull();
  });

  it("marks an individual grant and can reset it back to the default", async () => {
    await renderUi(<UserDetailPage userId="u1" />);
    expect(await screen.findByText("Individual authorization")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Reset to default" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Reset to default authorization?",
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Reset to default" }));

    await waitFor(() => expect(spies.resetUserGrant).toHaveBeenCalledWith("u1"));
    expect(await screen.findByText("Following the default authorization")).toBeTruthy();
  });

  it("shows a localized error when reset fails", async () => {
    spies.resetUserGrant.mockRejectedValueOnce(new Error("Reset rejected by server"));
    await renderUi(<UserDetailPage userId="u1" />);
    fireEvent.click(screen.getByRole("button", { name: "Reset to default" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Reset to default authorization?",
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Reset to default" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Failed to reset access settings");
  });
});
