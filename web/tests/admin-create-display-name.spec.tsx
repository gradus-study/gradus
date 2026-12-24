// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import AddUserDialog from "@/features/multi-user/components/AddUserDialog";
import { CreateUserError } from "@/lib/admin-api";

// Chinese copy makes the localization assertions meaningful: a raw English
// backend detail would stand out against the translated messages.
initI18n("zh");

const spies = vi.hoisted(() => ({
  createUser: vi.fn(),
  setUserRole: vi.fn(),
}));

// Keep the real CreateUserError class so instanceof mapping works; only the
// network calls are stubbed.
vi.mock("@/lib/admin-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/admin-api")>()),
  createUser: (...args: unknown[]) => spies.createUser(...args),
  setUserRole: (...args: unknown[]) => spies.setUserRole(...args),
}));

beforeEach(() => {
  vi.clearAllMocks();
  spies.createUser.mockResolvedValue({
    user_id: "u_new",
    username: "new",
    role: "user",
    is_admin: false,
    display_name: "李雷",
  });
  spies.setUserRole.mockResolvedValue(undefined);
});

async function renderDialog() {
  const onCreated = vi.fn();
  const onClose = vi.fn();
  await act(async () => {
    render(<AddUserDialog open onClose={onClose} onCreated={onCreated} />);
  });
  return { onCreated, onClose };
}

function fillCredentials() {
  fireEvent.change(screen.getByLabelText("用户名"), { target: { value: "new" } });
  fireEvent.change(screen.getByLabelText("密码"), { target: { value: "password123" } });
}

describe("the add-user dialog's optional display name", () => {
  it("shows a labelled, length-capped field with a fallback hint", async () => {
    await renderDialog();
    const input = screen.getByLabelText(/显示名称/);
    expect(input).toHaveAttribute("maxlength", "40");
    expect(screen.getByText("留空则显示用户名。")).toBeTruthy();
  });

  it("sends the trimmed display name to createUser", async () => {
    const { onCreated } = await renderDialog();
    fillCredentials();
    fireEvent.change(screen.getByLabelText(/显示名称/), { target: { value: "  李雷  " } });
    fireEvent.click(screen.getByRole("button", { name: "创建" }));
    await waitFor(() =>
      expect(spies.createUser).toHaveBeenCalledWith("new", "password123", "李雷"),
    );
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
  });

  it("sends an empty name when the field is left blank", async () => {
    await renderDialog();
    fillCredentials();
    fireEvent.click(screen.getByRole("button", { name: "创建" }));
    await waitFor(() =>
      expect(spies.createUser).toHaveBeenCalledWith("new", "password123", ""),
    );
  });

  it("maps a 422 display-name failure to the translated message", async () => {
    spies.createUser.mockRejectedValueOnce(
      new CreateUserError(422, "display_name must contain a visible character"),
    );
    const { onCreated } = await renderDialog();
    fillCredentials();
    fireEvent.change(screen.getByLabelText(/显示名称/), { target: { value: "   " } });
    fireEvent.click(screen.getByRole("button", { name: "创建" }));
    expect(await screen.findByText("显示名称无效")).toBeTruthy();
    expect(screen.queryByText("display_name must contain a visible character")).toBeNull();
    expect(onCreated).not.toHaveBeenCalled();
  });

  it("does not mislabel a username validation 422 as a display-name error", async () => {
    spies.createUser.mockRejectedValueOnce(
      new CreateUserError(422, "Enter a valid email address or username"),
    );
    await renderDialog();
    fillCredentials();
    fireEvent.click(screen.getByRole("button", { name: "创建" }));
    expect(await screen.findByText("Enter a valid email address or username")).toBeTruthy();
    expect(screen.queryByText("显示名称无效")).toBeNull();
  });
});
