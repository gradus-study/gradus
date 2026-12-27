// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import { DefaultGrantPage } from "@/features/multi-user/components/DefaultGrantPage";
import UserDetailPage from "@/features/multi-user/components/UserDetailPage";
import {
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => router,
  usePathname: () => "/admin/users/default-grant",
}));

let users: Record<string, unknown>[] = [];
let resources: Record<string, unknown> | null = null;
let grant: Record<string, unknown> | null = null;
let usesDefaultGrant = false;
let defaultGrantOverride: Record<string, unknown> | null = null;
let nextSaveDefaultFailure:
  | { kind: "response"; response: Response }
  | { kind: "reject"; reason: unknown }
  | null = null;
let failReset = false;
let calls: RecordedFetch[] = [];

beforeEach(() => {
  vi.clearAllMocks();
  invalidateAuthStatusCache();
  usesDefaultGrant = false;
  defaultGrantOverride = null;
  nextSaveDefaultFailure = null;
  failReset = false;
  users = [
    {
      id: "u1",
      username: "learner",
      display_name: "李雷",
      role: "user",
      created_at: "2026-01-01T00:00:00Z",
      avatar: "",
    },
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
    skills: [{ name: "alpha" }],
    tools: [{ name: "web_search" }],
    mcp_tools: [],
  };
  grant = {
    version: 2,
    user_id: "__default__",
    models: { llm: [{ profile_id: "p1", model_ids: ["m1"], source: "admin" }] },
    knowledge_bases: [],
    skills: [],
    enabled_tools: null,
    mcp_tools: null,
    exec_enabled: null,
  };

  ({ calls } = stubFetch((req) => {
    if (req.pathname === "/api/auth/status") {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        role: "admin",
        username: "admin",
      });
    }
    if (req.pathname === "/api/auth/users" && req.method === "GET") {
      return jsonResponse([...users]);
    }
    if (req.pathname === "/api/multi-user/admin/resources" && req.method === "GET") {
      return jsonResponse(resources);
    }
    if (req.pathname === "/api/multi-user/admin/default-grant") {
      if (req.method === "GET") {
        if (defaultGrantOverride) {
          const override = defaultGrantOverride;
          defaultGrantOverride = null;
          return jsonResponse(override);
        }
        return jsonResponse({
          grant: structuredClone(grant),
          configured: true,
        });
      }
      if (req.method === "PUT") {
        if (nextSaveDefaultFailure) {
          const failure = nextSaveDefaultFailure;
          nextSaveDefaultFailure = null;
          if (failure.kind === "reject") {
            return Promise.reject(failure.reason);
          }
          return failure.response;
        }
        const body = req.json() as { grant: Record<string, unknown> };
        return jsonResponse({ grant: body.grant, configured: true });
      }
    }
    const grantMatch = req.pathname.match(/^\/api\/multi-user\/users\/([^/]+)\/grants$/);
    if (grantMatch) {
      if (req.method === "GET") {
        return jsonResponse({
          grant: structuredClone(grant),
          uses_default_grant: usesDefaultGrant,
        });
      }
      if (req.method === "PUT") {
        const body = req.json() as { grant: Record<string, unknown> };
        return jsonResponse({ grant: body.grant });
      }
      if (req.method === "DELETE") {
        if (failReset) {
          failReset = false;
          return jsonResponse({ detail: "Reset rejected by server" }, 500);
        }
        return jsonResponse({
          grant: structuredClone(grant),
          uses_default_grant: true,
          removed: true,
        });
      }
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

describe("the default authorization page", () => {
  it("edits the system default grant through the shared access sections", async () => {
    await renderUi(<DefaultGrantPage />);
    expect(await screen.findByRole("heading", { name: "Default authorization" })).toBeTruthy();
    expect(
      calls.filter(
        (c) => c.pathname === "/api/multi-user/admin/default-grant" && c.method === "GET",
      ),
    ).toHaveLength(1);

    const access = screen
      .getByRole("heading", { name: "Access" })
      .closest("section") as HTMLElement;
    fireEvent.click(within(access).getAllByRole("button", { name: "Change" })[0]);
    const dialog = await screen.findByRole("dialog", { name: "Models" });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /Model 2/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    const saveCalls = () =>
      calls.filter(
        (c) => c.pathname === "/api/multi-user/admin/default-grant" && c.method === "PUT",
      );
    await waitFor(() => expect(saveCalls()).toHaveLength(1));
    const saved = (saveCalls()[0].json() as { grant: Record<string, unknown> }).grant;
    expect((saved.models as { llm: Array<{ model_ids: string[] }> }).llm[0].model_ids).toEqual([
      "m1",
      "m2",
    ]);
    expect(saved.skills).toEqual([]);
  });

  it("shows the backend detail when saving a section fails, and falls back to i18n otherwise", async () => {
    nextSaveDefaultFailure = {
      kind: "response",
      response: jsonResponse({ detail: "Raw backend validation detail" }, 422),
    };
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

    nextSaveDefaultFailure = { kind: "reject", reason: "non-error failure" };
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Failed to save");
  });

  it("shows an alert when the default authorization file on disk is malformed", async () => {
    defaultGrantOverride = {
      grant: structuredClone(grant),
      configured: false,
      error: "malformed",
    };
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
    usesDefaultGrant = true;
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

    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            c.pathname === "/api/multi-user/users/u1/grants" && c.method === "DELETE",
        ),
      ).toBe(true),
    );
    expect(await screen.findByText("Following the default authorization")).toBeTruthy();
  });

  it("shows a localized error when reset fails", async () => {
    failReset = true;
    await renderUi(<UserDetailPage userId="u1" />);
    fireEvent.click(screen.getByRole("button", { name: "Reset to default" }));
    const dialog = await screen.findByRole("alertdialog", {
      name: "Reset to default authorization?",
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Reset to default" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Failed to reset access settings");
  });
});
