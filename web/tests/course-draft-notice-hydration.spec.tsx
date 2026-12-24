// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * A draft notice the server stored as a `system` row survives hydration, while
 * every other system row is still dropped (they are backend grounding, never chat bubbles).
 */
import { useEffect } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import {
  ChatStateAdapterProvider,
  useChatStateAdapter,
} from "@/features/chat/ChatStateAdapter";

const mocks = vi.hoisted(() => ({ getSession: vi.fn() }));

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
    sendAwaitingAck() {
      return Promise.resolve(true);
    }
  },
}));

function Probe() {
  const { state, loadSession } = useChatStateAdapter();
  useEffect(() => {
    void loadSession("sess_1");
  }, [loadSession]);
  return (
    <ol data-testid="messages">
      {state.messages.map((message) => (
        <li key={message.id} data-role={message.role} data-notice={message.draftNotice?.kind ?? ""}>
          {message.content}
        </li>
      ))}
    </ol>
  );
}

describe("draft notices in the persisted conversation", () => {
  it("keeps the draft notice and drops other system rows", async () => {
    mocks.getSession.mockResolvedValue({
      session_id: "sess_1",
      id: "sess_1",
      messages: [
        {
          id: 1,
          session_id: "sess_1",
          role: "user",
          content: "帮我建一门信号与系统的课",
          events: [],
          attachments: [],
          created_at: 0,
        },
        {
          id: 2,
          session_id: "sess_1",
          role: "assistant",
          content: "下面是课程草案。",
          events: [],
          attachments: [],
          created_at: 0,
        },
        {
          id: 3,
          session_id: "sess_1",
          role: "system",
          content: "你修改了草案：第 3 节标题，删除第 5 节",
          events: [],
          attachments: [],
          created_at: 0,
          metadata: { notice: "draft_edit_summary", path_id: "path_1", version: 2 },
        },
        {
          id: 4,
          session_id: "sess_1",
          role: "system",
          content: "quiz follow-up grounding",
          events: [],
          attachments: [],
          created_at: 0,
        },
      ],
      preferences: {},
    });

    render(
      <ChatStateAdapterProvider>
        <Probe />
      </ChatStateAdapterProvider>,
    );

    await waitFor(() => expect(screen.getByTestId("messages").children).toHaveLength(3));
    const [notice] = screen.getByTestId("messages").querySelectorAll('[data-role="system"]');
    expect(notice).toHaveAttribute("data-notice", "draft_edit_summary");
    expect(notice).toHaveTextContent("你修改了草案：第 3 节标题，删除第 5 节");
    expect(screen.queryByText("quiz follow-up grounding")).toBeNull();
  });
});
