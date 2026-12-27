// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { CodexOAuthCard } from "@/components/settings/CodexOAuthCard";
import type { CodexOAuthStatus } from "@/lib/codex-oauth";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";
import { renderWithSettings } from "@/tests/helpers/settings-shell";

initI18n("en");

vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

function makeStatus(
  overrides: Partial<CodexOAuthStatus> = {},
): CodexOAuthStatus {
  return {
    connection: "disconnected",
    operation_id: null,
    operation_state: null,
    authorize_url: null,
    expires_in: null,
    callback_port: null,
    callback_forward_port: null,
    redirect_uri: null,
    model_count: 0,
    catalog_source: null,
    catalog_fetched_at: null,
    active_model: null,
    models: [],
    activated: false,
    error_code: null,
    ...overrides,
  };
}

let currentStatus: CodexOAuthStatus;
let calls: RecordedFetch[];
const originalLocation = window.location;

function setHostname(hostname: string) {
  Object.defineProperty(window, "location", {
    configurable: true,
    value: {
      ...originalLocation,
      hostname,
      assign: vi.fn(),
    },
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  currentStatus = makeStatus();
  setHostname("localhost");

  ({ calls } = stubFetch((req) => {
    // A learner's settings: the shared model catalog is not theirs to edit.
    if (req.pathname === "/api/settings" && req.method === "GET") {
      return jsonResponse({ ui: { theme: "light", language: "en" } });
    }
    if (req.pathname.endsWith("/providers/openai-codex/oauth/status")) {
      return jsonResponse(currentStatus);
    }
    if (
      req.pathname.endsWith("/providers/openai-codex/oauth/start") &&
      req.method === "POST"
    ) {
      const started = {
        operation_id: "op-1",
        authorize_url: "https://auth.example.com/authorize",
        expires_in: 300,
        callback_port: 1457,
        callback_forward_port: 4782,
        redirect_uri: "http://localhost:1457/auth/callback",
        ssh_forward_command:
          "ssh -N -L 1457:127.0.0.1:4782 <ssh-user>@codex.example.com",
      };
      currentStatus = makeStatus({
        connection: "authorizing",
        operation_id: "op-1",
        operation_state: "waiting",
        authorize_url: started.authorize_url,
        expires_in: 275,
        callback_port: 1457,
        callback_forward_port: 4782,
        redirect_uri: started.redirect_uri,
      });
      return jsonResponse(started);
    }
    if (
      req.pathname.endsWith("/providers/openai-codex/oauth/cancel") &&
      req.method === "POST"
    ) {
      currentStatus = makeStatus({
        operation_id: "op-1",
        operation_state: "cancelled",
      });
      return jsonResponse(currentStatus);
    }
    if (
      req.pathname.endsWith("/providers/openai-codex/models/reasoning-effort") &&
      req.method === "POST"
    ) {
      const body = req.json() as {
        model: string;
        reasoning_effort: string | null;
      };
      currentStatus = {
        ...currentStatus,
        models: currentStatus.models.map((m) =>
          m.model === body.model
            ? { ...m, reasoning_effort: body.reasoning_effort }
            : m,
        ),
      };
      return jsonResponse(currentStatus);
    }
    if (
      req.pathname.endsWith("/providers/openai-codex/oauth/logout") &&
      req.method === "POST"
    ) {
      currentStatus = makeStatus();
      return jsonResponse(currentStatus);
    }
    return undefined;
  }));
});

afterEach(() => {
  Object.defineProperty(window, "location", {
    configurable: true,
    value: originalLocation,
  });
});

describe("CodexOAuthCard", () => {
  it("opens the auth popup before awaiting login start on localhost", async () => {
    const popup = { opener: window, location: { replace: vi.fn() }, close: vi.fn() };
    const openSpy = vi
      .spyOn(window, "open")
      .mockReturnValue(popup as unknown as Window);

    await renderWithSettings(<CodexOAuthCard />, calls);
    const signIn = await screen.findByRole("button", {
      name: "Sign in with Codex",
    });

    await act(async () => {
      fireEvent.click(signIn);
    });

    await waitFor(() =>
      expect(popup.location.replace).toHaveBeenCalledWith(
        "https://auth.example.com/authorize",
      ),
    );
    expect(openSpy).toHaveBeenCalledWith("about:blank", "_blank", "popup");
    openSpy.mockRestore();
  });

  it("shows remote SSH guidance without auto-opening a window and clears it on cancel", async () => {
    setHostname("codex.example.com");
    const openSpy = vi.spyOn(window, "open").mockReturnValue(null);

    await renderWithSettings(<CodexOAuthCard />, calls);
    const signIn = await screen.findByRole("button", {
      name: "Sign in with Codex",
    });

    await act(async () => {
      fireEvent.click(signIn);
    });

    await screen.findByText("Remote OAuth authorization");
    expect(
      screen.getByText(
        "ssh -N -L 1457:127.0.0.1:4782 <ssh-user>@codex.example.com",
      ),
    ).toBeTruthy();
    expect(openSpy).not.toHaveBeenCalled();

    fireEvent.click(
      screen.getByRole("button", { name: "Open authorization" }),
    );
    expect(openSpy).toHaveBeenCalledWith(
      "https://auth.example.com/authorize",
      "_blank",
      "noopener",
    );

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    });
    await waitFor(() =>
      expect(screen.queryByText("Remote OAuth authorization")).toBeNull(),
    );
    openSpy.mockRestore();
  });

  it("lets non-admin users update owner-scoped Codex reasoning effort and sign out", async () => {
    currentStatus = makeStatus({
      connection: "connected",
      model_count: 1,
      models: [
        {
          model: "gpt-5.6-sol",
          name: "GPT-5.6 Sol",
          reasoning_effort: "medium",
          supported_reasoning_levels: ["low", "medium", "high"],
        },
      ],
    });

    await renderWithSettings(<CodexOAuthCard />, calls);
    const select = (await screen.findByLabelText(
      "GPT-5.6 Sol",
    )) as HTMLSelectElement;

    await act(async () => {
      fireEvent.change(select, { target: { value: "high" } });
    });

    await waitFor(() =>
      expect(
        calls.some(
          (c) =>
            c.pathname.endsWith("/providers/openai-codex/models/reasoning-effort") &&
            c.method === "POST",
        ),
      ).toBe(true),
    );
    const effortCall = calls.find((c) =>
      c.pathname.endsWith("/providers/openai-codex/models/reasoning-effort"),
    )!;
    expect(effortCall.json()).toEqual({
      model: "gpt-5.6-sol",
      reasoning_effort: "high",
    });

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    });
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Sign in with Codex" }),
      ).toBeTruthy(),
    );
  });
});
