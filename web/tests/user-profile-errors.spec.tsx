// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { invalidateAuthStatusCache } from "@/lib/auth";
import ProfilePage from "@/app/(utility)/profile/page";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

// Chinese copy makes the assertion meaningful: a raw English reason.message
// would stand out against the translated fallbacks.
initI18n("zh");

const router = vi.hoisted(() => ({ replace: vi.fn(), push: vi.fn() }));

vi.mock("next/navigation", () => ({ useRouter: () => router }));

let removeAvatarError: string | null = null;
let changePasswordError: string | null = null;

beforeEach(() => {
  invalidateAuthStatusCache();
  removeAvatarError = null;
  changePasswordError = null;
  stubFetch((request) => {
    if (request.pathname === "/api/auth/status") {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        user_id: "u1",
        username: "learner",
        role: "user",
        avatar: "img:abc",
        display_name: null,
      });
    }
    if (request.pathname === "/api/auth/profile" && request.method === "GET") {
      return jsonResponse({
        id: "u1",
        username: "learner",
        avatar: "img:abc",
        role: "user",
        can_change_password: true,
        must_change_password: false,
        created_at: "2026-01-01T00:00:00Z",
      });
    }
    if (request.pathname === "/api/auth/profile/avatar" && request.method === "DELETE") {
      if (removeAvatarError !== null) {
        return jsonResponse({ detail: removeAvatarError }, 400);
      }
      return jsonResponse({ ok: true });
    }
    if (request.pathname === "/api/auth/profile/password" && request.method === "PUT") {
      if (changePasswordError !== null) {
        return jsonResponse({ detail: changePasswordError }, 400);
      }
      return jsonResponse({ ok: true });
    }
    return undefined;
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function openAvatarDialog() {
  fireEvent.click(await screen.findByRole("button", { name: "更换头像" }));
  await screen.findByRole("dialog", { name: "头像" });
}

describe("profile errors are translated, never raw", () => {
  it("maps a known avatar failure to its translation", async () => {
    removeAvatarError = "Failed to remove avatar";
    render(<ProfilePage />);
    await openAvatarDialog();
    fireEvent.click(screen.getByRole("button", { name: "移除照片" }));
    expect(await screen.findByText("移除头像失败")).toBeTruthy();
  });

  it("falls back to a generic translated error for an unknown message", async () => {
    removeAvatarError = "upstream detail nobody translated";
    render(<ProfilePage />);
    await openAvatarDialog();
    fireEvent.click(screen.getByRole("button", { name: "移除照片" }));
    expect(await screen.findByText("出了点问题。")).toBeTruthy();
    expect(screen.queryByText("upstream detail nobody translated")).toBeNull();
  });

  it("maps the wrong-current-password failure and hides other detail", async () => {
    changePasswordError = "Current password is incorrect";
    render(<ProfilePage />);
    // The password fields live in the change-password dialog now.
    fireEvent.click(await screen.findByRole("button", { name: "修改密码" }));
    await screen.findByRole("dialog");
    fireEvent.change(screen.getByLabelText("当前密码"), { target: { value: "old-password" } });
    fireEvent.change(screen.getByLabelText("新密码"), { target: { value: "new-password-1" } });
    fireEvent.change(screen.getByLabelText("确认新密码"), { target: { value: "new-password-1" } });
    fireEvent.click(screen.getByRole("button", { name: "更新密码" }));
    expect(await screen.findByText("当前密码不正确")).toBeTruthy();

    changePasswordError = "raw server detail";
    fireEvent.click(screen.getByRole("button", { name: "更新密码" }));
    expect(await screen.findByText("修改密码失败")).toBeTruthy();
    expect(screen.queryByText("raw server detail")).toBeNull();
  });
});
