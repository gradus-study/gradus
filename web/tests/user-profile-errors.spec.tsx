// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import ProfilePage from "@/app/(utility)/profile/page";

// Chinese copy makes the assertion meaningful: a raw English reason.message
// would stand out against the translated fallbacks.
initI18n("zh");

const api = vi.hoisted(() => ({
  removeAvatarImage: vi.fn(),
  changeOwnPassword: vi.fn(),
}));

const router = vi.hoisted(() => ({ replace: vi.fn(), push: vi.fn() }));

vi.mock("next/navigation", () => ({ useRouter: () => router }));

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
    role: "user",
    avatar: "img:abc",
    display_name: null,
  }),
  patchAuthStatusCache: vi.fn(),
}));

vi.mock("@/lib/profile-api", () => ({
  getProfile: async () => ({
    id: "u1",
    username: "learner",
    avatar: "img:abc",
    role: "user",
    can_change_password: true,
    must_change_password: false,
  }),
  removeAvatarImage: (...args: unknown[]) => api.removeAvatarImage(...args),
  changeOwnPassword: (...args: unknown[]) => api.changeOwnPassword(...args),
  setOwnDisplayName: vi.fn(),
  setAvatarMarker: vi.fn(),
  DisplayNameError: class DisplayNameError extends Error {
    status: number;
    constructor(status: number, message: string) {
      super(message);
      this.status = status;
    }
  },
  uploadAvatarImage: vi.fn(),
  avatarImageUrl: (id: string) => `/api/users/${id}/avatar`,
}));

vi.mock("@/lib/avatar-crop", () => ({
  cropAvatarToSquareBlob: async (file: File) => file,
  MAX_AVATAR_SOURCE_BYTES: 5_000_000,
}));

beforeEach(() => {
  api.removeAvatarImage.mockReset();
  api.changeOwnPassword.mockReset();
});

async function openAvatarDialog() {
  fireEvent.click(await screen.findByRole("button", { name: "更换头像" }));
  await screen.findByRole("dialog", { name: "头像" });
}

describe("profile errors are translated, never raw", () => {
  it("maps a known avatar failure to its translation", async () => {
    api.removeAvatarImage.mockRejectedValue(new Error("Failed to remove avatar"));
    render(<ProfilePage />);
    await openAvatarDialog();
    fireEvent.click(screen.getByRole("button", { name: "移除照片" }));
    expect(await screen.findByText("移除头像失败")).toBeTruthy();
  });

  it("falls back to a generic translated error for an unknown message", async () => {
    api.removeAvatarImage.mockRejectedValue(new Error("upstream detail nobody translated"));
    render(<ProfilePage />);
    await openAvatarDialog();
    fireEvent.click(screen.getByRole("button", { name: "移除照片" }));
    expect(await screen.findByText("出了点问题。")).toBeTruthy();
    expect(screen.queryByText("upstream detail nobody translated")).toBeNull();
  });

  it("maps the wrong-current-password failure and hides other detail", async () => {
    api.changeOwnPassword.mockRejectedValue(new Error("Current password is incorrect"));
    render(<ProfilePage />);
    // The password fields live in the change-password dialog now.
    fireEvent.click(await screen.findByRole("button", { name: "修改密码" }));
    await screen.findByRole("dialog");
    fireEvent.change(screen.getByLabelText("当前密码"), { target: { value: "old-password" } });
    fireEvent.change(screen.getByLabelText("新密码"), { target: { value: "new-password-1" } });
    fireEvent.change(screen.getByLabelText("确认新密码"), { target: { value: "new-password-1" } });
    fireEvent.click(screen.getByRole("button", { name: "更新密码" }));
    expect(await screen.findByText("当前密码不正确")).toBeTruthy();

    api.changeOwnPassword.mockRejectedValue(new Error("raw server detail"));
    fireEvent.click(screen.getByRole("button", { name: "更新密码" }));
    expect(await screen.findByText("修改密码失败")).toBeTruthy();
    expect(screen.queryByText("raw server detail")).toBeNull();
  });
});
