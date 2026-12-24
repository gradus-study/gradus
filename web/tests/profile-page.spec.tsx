// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import ProfilePage from "@/app/(utility)/profile/page";

initI18n("en");

const state = vi.hoisted(() => ({
  profile: {
    id: "u1",
    username: "learner",
    display_name: null as string | null,
    avatar: "",
    role: "user",
    can_change_password: true,
    must_change_password: false,
    created_at: "2026-01-01T00:00:00Z",
  },
  changeOwnPassword: vi.fn(),
  setOwnDisplayName: vi.fn(),
}));

const router = vi.hoisted(() => ({ replace: vi.fn(), push: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => router,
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
  fetchAuthStatus: async () => ({
    enabled: true,
    authenticated: true,
    user_id: "u1",
    username: "learner",
    role: state.profile.role,
    avatar: "",
    display_name: state.profile.display_name,
  }),
  patchAuthStatusCache: vi.fn(),
}));

vi.mock("@/lib/profile-api", () => ({
  getProfile: async () => ({ ...state.profile }),
  changeOwnPassword: (...args: unknown[]) => state.changeOwnPassword(...args),
  setOwnDisplayName: (...args: unknown[]) => state.setOwnDisplayName(...args),
  setAvatarMarker: vi.fn(),
  DisplayNameError: class DisplayNameError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
  uploadAvatarImage: vi.fn(),
  removeAvatarImage: vi.fn(),
  avatarImageUrl: (id: string) => `/api/users/${id}/avatar`,
}));

vi.mock("@/lib/avatar-crop", () => ({
  cropAvatarToSquareBlob: async (file: File) => file,
  MAX_AVATAR_SOURCE_BYTES: 5_000_000,
}));

beforeEach(() => {
  state.profile = {
    id: "u1",
    username: "learner",
    display_name: null,
    avatar: "",
    role: "user",
    can_change_password: true,
    must_change_password: false,
    created_at: "2026-01-01T00:00:00Z",
  };
  state.changeOwnPassword.mockReset();
  state.changeOwnPassword.mockResolvedValue(undefined);
  state.setOwnDisplayName.mockReset();
  state.setOwnDisplayName.mockImplementation(async (value: string) => value || null);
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
    expect(state.changeOwnPassword).not.toHaveBeenCalled();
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
    expect(state.changeOwnPassword).toHaveBeenCalledWith(
      "old-password",
      "new-password-1",
    );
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
    await waitFor(() =>
      expect(state.setOwnDisplayName).toHaveBeenCalledWith("Ada L."),
    );
    expect(await screen.findByText("Ada L.")).toBeTruthy();

    // Esc cancels a fresh edit without saving.
    state.setOwnDisplayName.mockClear();
    fireEvent.click(screen.getByRole("button", { name: "Change display name" }));
    const again = await screen.findByLabelText("Display name");
    fireEvent.change(again, { target: { value: "Discarded" } });
    fireEvent.keyDown(again, { key: "Escape" });
    await waitFor(() =>
      expect(screen.queryByLabelText("Display name")).toBeNull(),
    );
    expect(state.setOwnDisplayName).not.toHaveBeenCalled();
    expect(screen.queryByText("Discarded")).toBeNull();
  });

  it("shows the admin badge only for admins", async () => {
    state.profile.role = "admin";
    const admin = render(<ProfilePage />);
    await screen.findByRole("button", { name: "Change avatar" });
    expect(screen.getByText("Administrator")).toBeTruthy();
    admin.unmount();

    state.profile.role = "user";
    render(<ProfilePage />);
    await screen.findByRole("button", { name: "Change avatar" });
    expect(screen.queryByText("Administrator")).toBeNull();
  });
});
