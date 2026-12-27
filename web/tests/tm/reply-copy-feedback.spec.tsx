// MIT-licensed project file (not derived from DeepTutor sources).
// Copy feedback resets on visibility, focus, remount and asynchronous completion.
import { act, fireEvent, render, waitFor, within } from "@testing-library/react";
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

  describe("copy feedback and tooltip lifecycle", () => {
    afterEach(() => {
      vi.useRealTimers();
      vi.restoreAllMocks();
    });

    const setVisibility = (state: "hidden" | "visible") => {
      Object.defineProperty(document, "visibilityState", {
        configurable: true,
        value: state,
      });
      Object.defineProperty(document, "hidden", {
        configurable: true,
        value: state === "hidden",
      });
      fireEvent(document, new Event("visibilitychange"));
    };

    it("resets copied state and hides any tooltip when the page becomes hidden and visible again", async () => {
      const user = userEvent.setup();
      const copy = vi.fn(async () => undefined);
      const { container } = render(
        <ChatMessageList
          messages={messages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={copy}
          onRegenerateMessage={() => undefined}
          revealActions
        />,
      );
      const reply = within(container.querySelector('[data-chat-message-id="2"]') as HTMLElement);
      const copyBtn = reply.getByRole("button", { name: "Copy" });

      await user.click(copyBtn);
      expect(copy).toHaveBeenCalledWith("Answer one");
      await waitFor(() =>
        expect(reply.getByRole("button", { name: "Copied" })).toBeInTheDocument(),
      );
      // Pointer click must not leave focus stranded on the button.
      expect(copyBtn).not.toHaveFocus();
      expect(document.body.querySelector('[role="tooltip"].fixed')).toBeNull();

      act(() => {
        setVisibility("hidden");
        setVisibility("visible");
      });

      expect(reply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
      expect(reply.queryByRole("button", { name: "Copied" })).toBeNull();
      expect(document.body.querySelector('[role="tooltip"].fixed')).toBeNull();
    });

    it("resets copied state when the window blurs and when the timer expires", async () => {
      vi.useFakeTimers();
      const copy = vi.fn(async () => undefined);
      const { container } = render(
        <ChatMessageList
          messages={messages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={copy}
          onRegenerateMessage={() => undefined}
          revealActions
        />,
      );
      const reply = within(container.querySelector('[data-chat-message-id="2"]') as HTMLElement);

      await act(async () => {
        fireEvent.click(reply.getByRole("button", { name: "Copy" }));
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(reply.getByRole("button", { name: "Copied" })).toBeInTheDocument();

      act(() => {
        vi.advanceTimersByTime(1600);
      });
      expect(reply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
      expect(reply.queryByRole("button", { name: "Copied" })).toBeNull();

      await act(async () => {
        fireEvent.click(reply.getByRole("button", { name: "Copy" }));
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(reply.getByRole("button", { name: "Copied" })).toBeInTheDocument();

      act(() => {
        fireEvent(window, new Event("blur"));
      });
      expect(reply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
      expect(reply.queryByRole("button", { name: "Copied" })).toBeNull();
    });

    it("starts idle on remount after unmounting while copied", async () => {
      const user = userEvent.setup();
      const copy = vi.fn(async () => undefined);
      const first = render(
        <ChatMessageList
          messages={messages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={copy}
          onRegenerateMessage={() => undefined}
          revealActions
        />,
      );
      const firstReply = within(first.container.querySelector('[data-chat-message-id="2"]') as HTMLElement);
      await user.click(firstReply.getByRole("button", { name: "Copy" }));
      await waitFor(() =>
        expect(firstReply.getByRole("button", { name: "Copied" })).toBeInTheDocument(),
      );
      first.unmount();

      const second = render(
        <ChatMessageList
          messages={messages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={copy}
          onRegenerateMessage={() => undefined}
          revealActions
        />,
      );
      const secondReply = within(second.container.querySelector('[data-chat-message-id="2"]') as HTMLElement);
      expect(secondReply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
      expect(secondReply.queryByRole("button", { name: "Copied" })).toBeNull();
    });

    it("clears previous feedback when a new copy starts and ignores out-of-order completions", async () => {
      vi.useFakeTimers();
      const deferred = () => {
        let resolve!: () => void;
        let reject!: (err: unknown) => void;
        const promise = new Promise<void>((res, rej) => {
          resolve = res;
          reject = rej;
        });
        return { promise, resolve, reject };
      };

      const first = deferred();
      const second = deferred();
      const third = deferred();
      const copy = vi
        .fn()
        .mockReturnValueOnce(first.promise)
        .mockReturnValueOnce(second.promise)
        .mockReturnValueOnce(third.promise);

      const { container } = render(
        <ChatMessageList
          messages={messages}
          isStreaming={false}
          sessionId="s1"
          onCopyAssistantMessage={copy}
          onRegenerateMessage={() => undefined}
          revealActions
        />,
      );
      const reply = within(container.querySelector('[data-chat-message-id="2"]') as HTMLElement);

      // 1. First copy succeeds -> shows "Copied".
      await act(async () => {
        fireEvent.click(reply.getByRole("button", { name: "Copy" }));
        first.resolve();
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(reply.getByRole("button", { name: "Copied" })).toBeInTheDocument();

      // 2. Second copy starts before the 1600ms timer expires and stays pending:
      //    previous "Copied" feedback must clear immediately.
      await act(async () => {
        fireEvent.click(reply.getByRole("button", { name: "Copied" }));
        await Promise.resolve();
      });
      expect(reply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
      expect(reply.queryByRole("button", { name: "Copied" })).toBeNull();

      // 3. Third copy starts while second is still pending, and completes first.
      await act(async () => {
        fireEvent.click(reply.getByRole("button", { name: "Copy" }));
        third.resolve();
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(reply.getByRole("button", { name: "Copied" })).toBeInTheDocument();

      // 4. Stale second copy rejects out of order -> must not overwrite "Copied".
      await act(async () => {
        second.reject(new Error("stale failure"));
        await Promise.resolve();
        await Promise.resolve();
      });
      expect(reply.getByRole("button", { name: "Copied" })).toBeInTheDocument();
      expect(reply.queryByRole("button", { name: "Could not copy" })).toBeNull();

      // 5. Latest copy's 1600ms timer resets back to "Copy".
      act(() => {
        vi.advanceTimersByTime(1600);
      });
      expect(reply.getByRole("button", { name: "Copy" })).toBeInTheDocument();
    });
  });
});
