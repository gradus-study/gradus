// MIT-licensed project file (not derived from DeepTutor sources).
// Reply action ordering, regeneration and retry across conversation modes.
import { act, render, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { ChatMessageList } from "@/features/chat/messages";
import { messages, setupReplyRow } from "@/tests/helpers/tm-reply-support";

vi.mock("@/components/Mermaid", async () => (await import("@/tests/helpers/tm-reply-support")).mermaidMock);
vi.mock("@/components/common/RichCodeBlock", async () => (await import("@/tests/helpers/tm-reply-support")).richCodeMock);

initI18n("en");

describe("the Gradus reply row", () => {
  beforeEach(setupReplyRow);
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("orders copy, regenerate, the surface's own, then read-aloud and delete, and hands the surface the question", () => {
    const extra = vi.fn(() => <button type="button">Extra</button>);
    const { container } = render(
      <ChatMessageList
        messages={messages}
        isStreaming={false}
        sessionId="s1"
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
        onDeleteTurn={() => undefined}
        revealActions
        assistantActions={extra}
      />,
    );
    const reply = within(container.querySelector('[data-chat-message-id="2"]') as HTMLElement);
    expect(reply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
    expect(reply.getByRole("button", { name: "Regenerate" })).toBeInTheDocument();
    const row = reply.getByRole("button", { name: "Extra" }).closest(".dt-msg-actions") as HTMLElement;
    expect(row).not.toBeNull();
    const names = within(row).getAllByRole("button").map((button) => button.getAttribute("aria-label") ?? button.textContent);
    expect(names.slice(0, 3)).toEqual(["Copy", "Regenerate", "Extra"]);
    expect(names[3]).toBe("Play aloud");
    expect(names[4]).toMatch(/Delete/);
    expect(extra).toHaveBeenCalledWith(
      expect.objectContaining({ id: 2 }),
      expect.objectContaining({ id: 1, content: "Question one" }),
    );
  });

  it("is unchanged elsewhere", () => {
    const { container } = render(
      <ChatMessageList
        messages={messages}
        isStreaming={false}
        sessionId="s1"
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );
    const reply = within(container.querySelector('[data-chat-message-id="2"]') as HTMLElement);
    expect(reply.getByRole("button", { name: "Play aloud" })).toBeInTheDocument();
    expect(container.querySelector(".dt-msg-actions")).toBeNull();
  });

  it("shows Regenerate on the last tm_mastery reply, hides it on earlier or streaming replies, and wires Regenerate/Retry clicks", async () => {
    const user = userEvent.setup();
    const onRegenerateMessage = vi.fn();
    const onRetryTurn = vi.fn();
    const tmMessages = [
      { id: 1, role: "user" as const, content: "Q1", capability: "tm_mastery", parentMessageId: null },
      { id: 2, role: "assistant" as const, content: "A1", parentMessageId: 1 },
      { id: 3, role: "user" as const, content: "Q2", capability: "tm_mastery", parentMessageId: 2 },
      { id: 4, role: "assistant" as const, content: "A2", parentMessageId: 3 },
    ];
    const { container, rerender, unmount } = render(
      <ChatMessageList
        messages={tmMessages}
        isStreaming={false}
        sessionId="s1"
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={onRegenerateMessage}
        revealActions
      />,
    );
    const firstReply = within(container.querySelector('[data-chat-message-id="2"]') as HTMLElement);
    const lastReply = within(container.querySelector('[data-chat-message-id="4"]') as HTMLElement);
    expect(firstReply.queryByRole("button", { name: "Regenerate" })).toBeNull();
    await user.click(lastReply.getByRole("button", { name: "Regenerate" }));
    expect(onRegenerateMessage).toHaveBeenCalledTimes(1);

    await act(async () => {
      rerender(
        <ChatMessageList
          messages={tmMessages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={onRegenerateMessage}
          onRetryTurn={onRetryTurn}
          revealActions
        />,
      );
      await Promise.resolve();
    });
    const retryReply = within(container.querySelector('[data-chat-message-id="4"]') as HTMLElement);
    expect(retryReply.queryByRole("button", { name: "Regenerate" })).toBeNull();
    await user.click(retryReply.getByRole("button", { name: "Retry" }));
    expect(onRetryTurn).toHaveBeenCalledWith(expect.objectContaining({ id: 3, capability: "tm_mastery" }));

    await act(async () => {
      rerender(
        <ChatMessageList
          messages={tmMessages}
          isStreaming
          sessionId="s1"
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={onRegenerateMessage}
          revealActions
        />,
      );
      await Promise.resolve();
    });
    const streamingLastReply = within(container.querySelector('[data-chat-message-id="4"]') as HTMLElement);
    expect(streamingLastReply.queryByRole("button", { name: "Regenerate" })).toBeNull();
    unmount();
  });

  it("allows chat Regenerate and Retry clicks on the last reply", async () => {
    const user = userEvent.setup();
    const onRegenerateMessage = vi.fn();
    const onRetryTurn = vi.fn();
    const solveMessages = [
      { id: 10, role: "user" as const, content: "Solve x^2 = 4", capability: "chat", parentMessageId: null },
      { id: 11, role: "assistant" as const, content: "x = 2 or x = -2", parentMessageId: 10 },
    ];
    const { container, rerender, unmount } = render(
      <ChatMessageList
        messages={solveMessages}
        isStreaming={false}
        sessionId="s1"
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={onRegenerateMessage}
        revealActions
      />,
    );
    const reply = within(container.querySelector('[data-chat-message-id="11"]') as HTMLElement);
    await user.click(reply.getByRole("button", { name: "Regenerate" }));
    expect(onRegenerateMessage).toHaveBeenCalledTimes(1);

    await act(async () => {
      rerender(
        <ChatMessageList
          messages={solveMessages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={onRegenerateMessage}
          onRetryTurn={onRetryTurn}
          revealActions
        />,
      );
      await Promise.resolve();
    });
    await user.click(reply.getByRole("button", { name: "Retry" }));
    expect(onRetryTurn).toHaveBeenCalledWith(expect.objectContaining({ id: 10, capability: "chat" }));
    unmount();
  });
});
