// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import ProfilePage from "@/app/(utility)/profile/page";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

initI18n("en");

const router = vi.hoisted(() => ({ replace: vi.fn(), push: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => router,
}));

let profile: {
  id: string;
  username: string;
  display_name: string | null;
  avatar: string;
  role: string;
  can_change_password: boolean;
  must_change_password: boolean;
  created_at: string;
};
let fetchControl: ReturnType<typeof stubFetch>;

beforeEach(() => {
  invalidateAuthStatusCache();
  profile = {
    id: "u1",
    username: "learner",
    display_name: null,
    avatar: "",
    role: "user",
    can_change_password: true,
    must_change_password: false,
    created_at: "2026-01-01T00:00:00Z",
  };
  fetchControl = stubFetch((request) => {
    if (request.pathname === "/api/auth/status") {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        user_id: profile.id,
        username: profile.username,
        role: profile.role,
        avatar: profile.avatar,
        display_name: profile.display_name,
      });
    }
    if (request.pathname === "/api/auth/profile" && request.method === "GET") {
      return jsonResponse({ ...profile });
    }
    if (request.pathname === "/api/auth/profile/password" && request.method === "PUT") {
      return jsonResponse({ ok: true });
    }
    if (request.pathname === "/api/auth/profile/display-name" && request.method === "PUT") {
      const body = request.json() as { display_name?: string };
      const value = body.display_name || null;
      profile.display_name = value;
      return jsonResponse({ ok: true, display_name: value });
    }
    return undefined;
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the profile page", () => {
  it("opens the change-avatar dialog from the avatar button itself", async () => {
    render(<ProfilePage />);
    const avatar = await screen.findByRole("button", { name: "Change avatar" });
    // The avatar is the single change-avatar action.
    expect(
      screen.getAllByRole("button", { name: "Change avatar" }),
    ).toHaveLength(1);
    fireEvent.click(avatar);
    const dialog = await screen.findByRole("dialog", { name: "Avatar" });
    expect(
      within(dialog).getByRole("button", { name: "Upload image" }),
    ).toBeTruthy();
  });

  it("keeps the password fields out of the page until Change opens the dialog", async () => {
    render(<ProfilePage />);
    await screen.findByRole("button", { name: "Change password" });
    expect(screen.queryByLabelText("Current password")).toBeNull();
    // The login username lives in the header, not a separate Username row.
    expect(screen.queryByText("Username")).toBeNull();
    expect(screen.getAllByText("learner").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Password")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Change password" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Change password",
    });
    for (const label of ["Current password", "New password", "Confirm new password"]) {
      expect(within(dialog).getByLabelText(label)).toBeTruthy();
    }
    expect(within(dialog).getByLabelText("Current password")).toHaveAttribute(
      "autocomplete",
      "current-password",
    );
    await waitFor(() =>
      expect(within(dialog).getByLabelText("Current password")).toHaveFocus(),
    );
  });

  it("shows the mismatch error without calling the API", async () => {
    render(<ProfilePage />);
    fireEvent.click(
      await screen.findByRole("button", { name: "Change password" }),
    );
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Current password"), {
      target: { value: "old-password" },
    });
    fireEvent.change(within(dialog).getByLabelText("New password"), {
      target: { value: "new-password-1" },
    });
    fireEvent.change(within(dialog).getByLabelText("Confirm new password"), {
      target: { value: "new-password-2" },
    });
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Update password" }),
    );
    expect(await screen.findByText("Passwords do not match")).toBeTruthy();
    expect(
      fetchControl.calls.filter((c) => c.pathname === "/api/auth/profile/password"),
    ).toHaveLength(0);
    expect(screen.getByRole("dialog")).toBeTruthy();
  });

  it("closes the dialog on success and shows the existing feedback", async () => {
    render(<ProfilePage />);
    fireEvent.click(
      await screen.findByRole("button", { name: "Change password" }),
    );
    const dialog = await screen.findByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Current password"), {
      target: { value: "old-password" },
    });
    fireEvent.change(within(dialog).getByLabelText("New password"), {
      target: { value: "new-password-1" },
    });
    fireEvent.change(within(dialog).getByLabelText("Confirm new password"), {
      target: { value: "new-password-1" },
    });
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Update password" }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const passwordCalls = fetchControl.calls.filter(
      (c) => c.pathname === "/api/auth/profile/password" && c.method === "PUT",
    );
    expect(passwordCalls).toHaveLength(1);
    expect(passwordCalls[0].json()).toEqual({
      current_password: "old-password",
      new_password: "new-password-1",
    });
    expect(
      screen.getByText("Password updated. Use it the next time you sign in."),
    ).toBeTruthy();
  });

  it("edits the display name inline: Enter saves, Esc cancels", async () => {
    render(<ProfilePage />);
    fireEvent.click(
      await screen.findByRole("button", { name: "Change display name" }),
    );
    const input = await screen.findByLabelText("Display name");
    fireEvent.change(input, { target: { value: "Ada L." } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => {
      const writes = fetchControl.calls.filter(
        (c) => c.pathname === "/api/auth/profile/display-name" && c.method === "PUT",
      );
      expect(writes).toHaveLength(1);
      expect(writes[0].json()).toEqual({ display_name: "Ada L." });
    });
    expect(await screen.findByText("Ada L.")).toBeTruthy();

    // Esc cancels a fresh edit without saving.
    fireEvent.click(screen.getByRole("button", { name: "Change display name" }));
    const again = await screen.findByLabelText("Display name");
    fireEvent.change(again, { target: { value: "Discarded" } });
    fireEvent.keyDown(again, { key: "Escape" });
    await waitFor(() =>
      expect(screen.queryByLabelText("Display name")).toBeNull(),
    );
    expect(
      fetchControl.calls.filter(
        (c) => c.pathname === "/api/auth/profile/display-name" && c.method === "PUT",
      ),
    ).toHaveLength(1);
    expect(screen.queryByText("Discarded")).toBeNull();
  });

  it("shows the admin badge only for admins", async () => {
    profile.role = "admin";
    const admin = render(<ProfilePage />);
    await screen.findByRole("button", { name: "Change avatar" });
    expect(screen.getByText("Administrator")).toBeTruthy();
    admin.unmount();

    invalidateAuthStatusCache();
    profile.role = "user";
    render(<ProfilePage />);
    await screen.findByRole("button", { name: "Change avatar" });
    expect(screen.queryByText("Administrator")).toBeNull();
  });
});
