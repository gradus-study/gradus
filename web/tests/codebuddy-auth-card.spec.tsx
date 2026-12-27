// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { CodeBuddyAuthCard } from "@/components/settings/CodeBuddyAuthCard";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";

initI18n("en");

let statusPayload: Record<string, unknown>;
let calls: RecordedFetch[];

beforeEach(() => {
  vi.clearAllMocks();
  statusPayload = {
    connection: "disconnected",
    operation_state: null,
    authorize_url: null,
    user_label: null,
    error_code: null,
  };
  ({ calls } = stubFetch((req) => {
    if (req.pathname === "/api/settings/providers/codebuddy/auth/status") {
      return jsonResponse(statusPayload);
    }
    if (
      req.pathname === "/api/settings/providers/codebuddy/auth/start" &&
      req.method === "POST"
    ) {
      statusPayload = {
        connection: "authorizing",
        operation_state: "waiting",
        authorize_url: "https://codebuddy.example/login",
        user_label: null,
        error_code: null,
      };
      return jsonResponse(statusPayload);
    }
    if (
      req.pathname === "/api/settings/providers/codebuddy/auth/logout" &&
      req.method === "POST"
    ) {
      statusPayload = {
        connection: "disconnected",
        operation_state: null,
        authorize_url: null,
        user_label: null,
        error_code: null,
      };
      return jsonResponse(statusPayload);
    }
    return undefined;
  }));
});

describe("CodeBuddyAuthCard", () => {
  it("starts browser login from the disconnected state", async () => {
    const popup = { location: { href: "" }, close: vi.fn() };
    const openSpy = vi
      .spyOn(window, "open")
      .mockReturnValue(popup as unknown as Window);

    render(<CodeBuddyAuthCard />);
    const signInButton = await screen.findByRole("button", {
      name: "Sign in with CodeBuddy",
    });

    await act(async () => {
      fireEvent.click(signInButton);
    });

    await screen.findByText("Waiting for browser authorization…");
    expect(openSpy).toHaveBeenCalledWith("about:blank", "_blank");
    expect(popup.location.href).toBe("https://codebuddy.example/login");
    expect(
      calls.some(
        (c) =>
          c.pathname === "/api/settings/providers/codebuddy/auth/start" &&
          c.method === "POST",
      ),
    ).toBe(true);
    openSpy.mockRestore();
  });

  it("signs out from a connected session", async () => {
    statusPayload = {
      connection: "connected",
      operation_state: "completed",
      authorize_url: null,
      user_label: "alice@example.com",
      error_code: null,
    };

    render(<CodeBuddyAuthCard />);
    await screen.findByText("Logged in as alice@example.com");

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    });

    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Sign in with CodeBuddy" }),
      ).toBeTruthy(),
    );
    expect(
      calls.some(
        (c) =>
          c.pathname === "/api/settings/providers/codebuddy/auth/logout" &&
          c.method === "POST",
      ),
    ).toBe(true);
  });
});
