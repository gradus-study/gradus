// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ChatStateAdapterProvider,
  useChatStateAdapter,
} from "@/features/chat/ChatStateAdapter";

const mocks = vi.hoisted(() => ({
  getSession: vi.fn(),
}));

vi.mock("@/lib/session-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/session-api")>()),
  getSession: mocks.getSession,
}));

vi.mock("@/features/chat/transport/UnifiedTurnClient", () => ({
  UnifiedTurnClient: class {
    connected = true;
    connect() {}
    disconnect() {}
    setResumeState() {}
    send() {}
  },
}));

const session = (preferences: Record<string, unknown>) => ({
  id: "restore-session",
  session_id: "restore-session",
  title: "Restore capability",
  status: "completed",
  created_at: 1,
  updated_at: 1,
  messages: [],
  preferences,
});

function Harness() {
  const { state, loadSession } = useChatStateAdapter();
  return (
    <>
      <button onClick={() => void loadSession("restore-session")}>Load</button>
      <output data-testid="capability">
        {state.activeCapability === null ? "null" : state.activeCapability}
      </output>
      <output data-testid="workspace">
        {state.workspaceMode === null ? "null" : state.workspaceMode}
      </output>
      <output data-testid="session">{state.sessionId ?? "draft"}</output>
    </>
  );
}

beforeEach(() => {
  mocks.getSession.mockReset();
});

describe("session capability restoration", () => {
  it.each([
    ["missing workspace mode", { capability: "tm_mastery" }, "null"],
    ["empty workspace mode", { capability: "tm_mastery", workspace_mode: "" }, "null"],
    [
      "mastery workspace",
      { capability: "tm_mastery", workspace_mode: "mastery_path" },
      "tm_mastery",
    ],
    ["ordinary chat", { capability: "chat" }, "chat"],
    ["ordinary research", { capability: "deep_research" }, "deep_research"],
    [
      "legacy workspace capability",
      { capability: "mastery_path", workspace_mode: "mastery_path" },
      "null",
    ],
  ])("restores %s", async (_label, preferences, expected) => {
    mocks.getSession.mockResolvedValue(session(preferences));
    render(
      <ChatStateAdapterProvider>
        <Harness />
      </ChatStateAdapterProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Load" }));
    await waitFor(() =>
      expect(screen.getByTestId("session")).toHaveTextContent("restore-session"),
    );
    await waitFor(() =>
      expect(screen.getByTestId("capability")).toHaveTextContent(expected),
    );
    const workspaceMode = (preferences as Record<string, unknown>).workspace_mode;
    expect(screen.getByTestId("workspace")).toHaveTextContent(
      workspaceMode === "mastery_path"
        ? "mastery_path"
        : "null",
    );
  });
});
