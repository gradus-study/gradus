// Modified by the Gradus project, 2026.
import { useEffect } from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ChatStateAdapterProvider,
  useChatStateAdapter,
} from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";
import { recordToasts } from "./helpers/toasts";

initI18n("en");
// eslint-disable-next-line no-restricted-properties -- The mock delivers these events on real zero-delay timers, and the client rejects events whose timestamps predate its real clock.
const eventTimestamp = () => Date.now() / 1000;

const transport = vi.hoisted(() => {
  type MockEvent = Record<string, unknown>;
  type EventListener = (event: MockEvent) => void;
  const instances: MockUnifiedTurnClient[] = [];

  class MockUnifiedTurnClient {
    /** When true, the turn stays open: nothing arrives unless a test calls `receive`. */
    static silent = false;
    connected = false;
    submitted: Array<Record<string, unknown>> = [];

    constructor(
      private readonly onEvent: EventListener,
      private readonly onClose?: () => void,
    ) {
      instances.push(this);
    }

    connect(): void {
      this.connected = true;
    }

    setResumeState(): void {}

    receive(event: MockEvent): void {
      this.onEvent(event);
    }

    disconnect(): void {
      this.connected = false;
      this.onClose?.();
    }

    send(message: Record<string, unknown>): void {
      if (message.type !== "start_turn" || MockUnifiedTurnClient.silent) return;
      window.setTimeout(() => {
        this.onEvent({
          type: "tool_result",
          source: "chat",
          stage: "responding",
          content: "",
          metadata: {
            tool_call_id: "call-1273",
            tool_metadata: {
              ask_user: {
                questions: [{ id: "source", prompt: "Which source?" }],
              },
            },
          },
          turn_id: "turn-1273",
          seq: 1,
          timestamp: eventTimestamp(),
        });
      }, 0);
      window.setTimeout(() => {
        this.onEvent({
          type: "done",
          source: "chat",
          stage: "responding",
          content: "",
          metadata: { status: "completed" },
          turn_id: "turn-1273",
          seq: 2,
          timestamp: eventTimestamp(),
        });
      }, 0);
    }

    sendAwaitingAck(message: Record<string, unknown>): Promise<boolean> {
      this.submitted.push(message);
      return Promise.resolve(true);
    }
  }

  return { MockUnifiedTurnClient, instances };
});

vi.mock("@/core/turn/UnifiedTurnClient", () => ({
  UnifiedTurnClient: transport.MockUnifiedTurnClient,
}));

afterEach(() => {
  transport.MockUnifiedTurnClient.silent = false;
});

function Harness() {
  const chat = useChatStateAdapter();

  useEffect(() => {
    chat.newSession();
    // Only initialize the draft once; the provider owns subsequent state.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div>
      <span data-testid="streaming">{String(chat.state.isStreaming)}</span>
      <button type="button" onClick={() => chat.sendMessage("hello")}>
        Start turn
      </button>
      <button
        type="button"
        onClick={() => {
          void chat.submitUserReply({
            text: "Knowledge center",
            answers: [{ questionId: "source", text: "Knowledge center" }],
          });
        }}
      >
        Submit answer
      </button>
    </div>
  );
}

describe("ask_user terminal turn state", () => {
  it("keeps the pending card addressable after a completed turn", async () => {
    const user = userEvent.setup();
    render(
      <ChatStateAdapterProvider>
        <Harness />
      </ChatStateAdapterProvider>,
    );

    await user.click(screen.getByRole("button", { name: "Start turn" }));
    await waitFor(() =>
      expect(screen.getByTestId("streaming")).toHaveTextContent("false"),
    );

    await user.click(screen.getByRole("button", { name: "Submit answer" }));
    await waitFor(() => {
      const client = transport.instances.at(-1);
      expect(client?.submitted.at(-1)).toMatchObject({
        type: "submit_user_reply",
        turn_id: "turn-1273",
        text: "Knowledge center",
      });
    });
  });

  it("does not call a turn lost when its connection closes right after the question", async () => {
    transport.MockUnifiedTurnClient.silent = true;
    const toasts = recordToasts();
    const user = userEvent.setup();
    render(
      <ChatStateAdapterProvider>
        <Harness />
      </ChatStateAdapterProvider>,
    );
    await user.click(screen.getByRole("button", { name: "Start turn" }));
    const client = transport.instances.at(-1)!;
    // Both arrive before the page is drawn again.
    act(() => {
      client.receive({
        type: "tool_result", source: "chat", stage: "responding", content: "",
        metadata: {
          tool_call_id: "call-1",
          tool_metadata: { ask_user: { questions: [{ id: "source", prompt: "Which source?" }] } },
        },
        turn_id: "turn-1", seq: 1, timestamp: 1,
      });
      client.disconnect();
    });

    expect(screen.getByTestId("streaming")).toHaveTextContent("true");
    expect(toasts.messages()).not.toContainEqual(
      expect.stringContaining("Connection lost"),
    );
  });
});
