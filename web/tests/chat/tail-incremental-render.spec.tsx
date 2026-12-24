import { act, render, waitFor } from "@testing-library/react";
import { type ComponentProps, createRef, useRef } from "react";
import { describe, expect, it, vi } from "vitest";

import {
  ChatMessageList,
  type ChatMessageListHandle,
} from "@/features/chat/messages";
import { initI18n } from "@/i18n/init";
import { useResolvedInk } from "@/vendor/thinking-orbs/theme";

initI18n("en");

type ChatMessageItem = ComponentProps<typeof ChatMessageList>["messages"][number];

function buildMessages(count: number): ChatMessageItem[] {
  const messages: ChatMessageItem[] = [];
  for (let i = 1; i <= count; i += 1) {
    messages.push({
      id: i,
      role: i % 2 === 1 ? "user" : "assistant",
      content: `Message ${i}`,
      parentMessageId: i === 1 ? null : i - 1,
    });
  }
  return messages;
}

describe("ChatMessageList incremental tail rendering", () => {
  it("renders only the tail rows in the first commit and reveals earlier rows in batches", async () => {
    const messages = buildMessages(16);
    const { container } = render(
      <ChatMessageList
        sessionId="session-16"
        messages={messages}
        isStreaming={false}
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );

    // First commit: only the tail 8 rows (ids 9..16) are rendered.
    const initialIds = [
      ...container.querySelectorAll<HTMLElement>("[data-chat-message-id]"),
    ].map((el) => Number(el.dataset.chatMessageId));
    expect(initialIds).toEqual([9, 10, 11, 12, 13, 14, 15, 16]);

    // Subsequent idle batches reveal the remaining rows (1..16).
    await waitFor(() => {
      const allIds = [
        ...container.querySelectorAll<HTMLElement>("[data-chat-message-id]"),
      ].map((el) => Number(el.dataset.chatMessageId));
      expect(allIds).toHaveLength(16);
      expect(allIds[0]).toBe(1);
      expect(allIds[15]).toBe(16);
    });
  });

  it("keeps top rows mounted when new messages append during streaming", async () => {
    const messages = buildMessages(10);
    const { container, rerender, unmount } = render(
      <ChatMessageList
        sessionId="session-stream"
        messages={messages}
        isStreaming={false}
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );

    await waitFor(() => {
      expect(
        container.querySelectorAll("[data-chat-message-id]"),
      ).toHaveLength(10);
    });

    const appended: ChatMessageItem[] = [
      ...messages,
      {
        id: 11,
        role: "user",
        content: "New question",
        parentMessageId: 10,
      },
      {
        id: 12,
        role: "assistant",
        content: "Streaming reply...",
        parentMessageId: 11,
      },
    ];
    rerender(
      <ChatMessageList
        sessionId="session-stream"
        messages={appended}
        isStreaming={true}
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );

    const idsAfterAppend = [
      ...container.querySelectorAll<HTMLElement>("[data-chat-message-id]"),
    ].map((el) => Number(el.dataset.chatMessageId));
    expect(idsAfterAppend).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]);
    unmount();
  });

  it("immediately reveals earlier rows when revealTurn is called on the list ref", () => {
    const messages = buildMessages(16);
    const listRef = createRef<ChatMessageListHandle>();
    const { container } = render(
      <ChatMessageList
        ref={listRef}
        sessionId="session-jump"
        messages={messages}
        isStreaming={false}
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );

    // Before jump: earliest turn key ("m1") is not in the DOM yet.
    expect(container.querySelector('[data-turn-key="m1"]')).toBeNull();

    // Jump/search requests "m1": all rows are revealed immediately.
    act(() => {
      listRef.current?.revealTurn("m1");
    });

    expect(container.querySelector('[data-turn-key="m1"]')).not.toBeNull();
    expect(
      container.querySelectorAll("[data-chat-message-id]"),
    ).toHaveLength(16);
  });

  it("compensates scrollTop when earlier rows are prepended above the tail", async () => {
    const messages = buildMessages(16);
    const offsetSpy = vi
      .spyOn(HTMLElement.prototype, "offsetTop", "get")
      .mockImplementation(function (this: HTMLElement) {
        if (!this.hasAttribute("data-chat-message-id")) return 0;
        const parent = this.parentElement;
        if (!parent) return 0;
        const siblings = [...parent.children].filter((el) =>
          el.hasAttribute("data-chat-message-id"),
        );
        const index = siblings.indexOf(this);
        return index >= 0 ? index * 100 : 0;
      });

    try {
      const { container } = render(
        <div style={{ overflowY: "auto", height: "400px" }} data-scroll-port>
          <div>
            <ChatMessageList
              sessionId="session-scroll"
              messages={messages}
              isStreaming={false}
              onCopyAssistantMessage={async () => undefined}
              onRegenerateMessage={() => undefined}
            />
          </div>
        </div>,
      );

      const scrollPort = container.querySelector<HTMLDivElement>("[data-scroll-port]")!;
      scrollPort.scrollTop = 400;

      await waitFor(() => {
        expect(
          container.querySelectorAll("[data-chat-message-id]"),
        ).toHaveLength(16);
      });

      // 8 earlier rows (2 batches of 4) were prepended at 100px each -> +800px.
      expect(scrollPort.scrollTop).toBe(1200);
    } finally {
      offsetSpy.mockRestore();
    }
  });

  it("reveals from the requested turn key onward via revealTurn(key) and ignores unknown keys", () => {
    vi.useFakeTimers();
    try {
      const messages = buildMessages(16);
      const listRef = createRef<ChatMessageListHandle>();
      const { container, unmount } = render(
        <ChatMessageList
          ref={listRef}
          sessionId="session-reveal-key"
          messages={messages}
          isStreaming={false}
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={() => undefined}
        />,
      );

      const visibleIds = () =>
        [
          ...container.querySelectorAll<HTMLElement>("[data-chat-message-id]"),
        ].map((el) => Number(el.dataset.chatMessageId));

      // Initial commit renders only the tail 8 rows (ids 9..16).
      expect(visibleIds()).toEqual([9, 10, 11, 12, 13, 14, 15, 16]);

      // Unknown key does not mount earlier rows.
      act(() => {
        listRef.current?.revealTurn("m999");
      });
      expect(visibleIds()).toEqual([9, 10, 11, 12, 13, 14, 15, 16]);

      // Requesting turn m5 reveals rows 5..16 without unnecessarily mounting 1..4 yet.
      act(() => {
        listRef.current?.revealTurn("m5");
      });
      expect(visibleIds()).toEqual([
        5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16,
      ]);

      unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps top visible rows mounted when a message is appended while batched tail reveal is still incomplete", () => {
    vi.useFakeTimers();
    try {
      const messages = buildMessages(16);
      const { container, rerender, unmount } = render(
        <ChatMessageList
          sessionId="session-incomplete-append"
          messages={messages}
          isStreaming={false}
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={() => undefined}
        />,
      );

      const visibleIds = () =>
        [
          ...container.querySelectorAll<HTMLElement>("[data-chat-message-id]"),
        ].map((el) => Number(el.dataset.chatMessageId));

      // Initial commit: tail 8 rows (9..16), batched reveal still incomplete.
      expect(visibleIds()).toEqual([9, 10, 11, 12, 13, 14, 15, 16]);
      const topRowBeforeAppend = container.querySelector<HTMLElement>(
        '[data-chat-message-id="9"]',
      );
      expect(topRowBeforeAppend).not.toBeNull();

      const appended: ChatMessageItem[] = [
        ...messages,
        {
          id: 17,
          role: "user",
          content: "Appended while reveal incomplete",
          parentMessageId: 16,
        },
      ];
      rerender(
        <ChatMessageList
          sessionId="session-incomplete-append"
          messages={appended}
          isStreaming={true}
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={() => undefined}
        />,
      );

      // Top visible row (id 9) must stay mounted (same DOM node) alongside the newly appended row (id 17).
      expect(visibleIds()).toEqual([9, 10, 11, 12, 13, 14, 15, 16, 17]);
      expect(
        container.querySelector<HTMLElement>('[data-chat-message-id="9"]'),
      ).toBe(topRowBeforeAppend);

      unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("immediately reveals all rows on beforeprint so long conversations print completely", () => {
    vi.useFakeTimers();
    try {
      const messages = buildMessages(16);
      const { container, unmount } = render(
        <ChatMessageList
          sessionId="session-print"
          messages={messages}
          isStreaming={false}
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={() => undefined}
        />,
      );

      expect(
        container.querySelectorAll("[data-chat-message-id]"),
      ).toHaveLength(8);

      act(() => {
        window.dispatchEvent(new Event("beforeprint"));
      });

      const allIds = [
        ...container.querySelectorAll<HTMLElement>("[data-chat-message-id]"),
      ].map((el) => Number(el.dataset.chatMessageId));
      expect(allIds).toHaveLength(16);
      expect(allIds[0]).toBe(1);
      expect(allIds[15]).toBe(16);

      unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it("immediately reveals all rows when matchMedia('print') matches", () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      "matchMedia",
      vi.fn().mockImplementation((query: string) => ({
        matches: query === "print",
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    );
    try {
      const messages = buildMessages(16);
      const { container, unmount } = render(
        <ChatMessageList
          sessionId="session-print-media"
          messages={messages}
          isStreaming={false}
          onCopyAssistantMessage={async () => undefined}
          onRegenerateMessage={() => undefined}
        />,
      );

      expect(
        container.querySelectorAll("[data-chat-message-id]"),
      ).toHaveLength(16);

      unmount();
    } finally {
      vi.unstubAllGlobals();
      vi.useRealTimers();
    }
  });
});

function InkProbe({
  index,
  className = "",
}: {
  index: number;
  className?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const ink = useResolvedInk(ref);
  return (
    <div
      ref={ref}
      className={className}
      data-ink-probe={index}
      data-ink={ink ?? ""}
    >
      probe
    </div>
  );
}

describe("useResolvedInk shared read", () => {
  it("reads getComputedStyle once across multiple mounted orbs with the same context", () => {
    const spy = vi.spyOn(window, "getComputedStyle").mockReturnValue({
      color: "rgb(10, 20, 30)",
    } as CSSStyleDeclaration);

    try {
      const { container } = render(
        <div>
          {[0, 1, 2, 3, 4].map((index) => (
            <InkProbe key={index} index={index} />
          ))}
        </div>,
      );

      expect(spy).toHaveBeenCalledTimes(1);
      const probes = [
        ...container.querySelectorAll<HTMLElement>("[data-ink-probe]"),
      ];
      expect(probes.every((el) => el.dataset.ink === "rgb(10, 20, 30)")).toBe(
        true,
      );
    } finally {
      spy.mockRestore();
    }
  });

  it("resolves distinct colors for mixed tones and inherited parent colors", () => {
    const spy = vi
      .spyOn(window, "getComputedStyle")
      .mockImplementation((el: Element) => {
        if (el.classList.contains("text-blue-600")) {
          return { color: "rgb(37, 99, 235)" } as CSSStyleDeclaration;
        }
        if (el.parentElement?.classList.contains("parent-red")) {
          return { color: "rgb(220, 38, 38)" } as CSSStyleDeclaration;
        }
        return { color: "rgb(17, 24, 39)" } as CSSStyleDeclaration;
      });

    try {
      const { container } = render(
        <div>
          <InkProbe index={0} className="text-[var(--primary)]" />
          <InkProbe index={1} className="text-blue-600" />
          <div className="parent-red">
            <InkProbe index={2} />
          </div>
        </div>,
      );

      const getInk = (idx: number) =>
        container.querySelector<HTMLElement>(`[data-ink-probe="${idx}"]`)
          ?.dataset.ink;
      expect(getInk(0)).toBe("rgb(17, 24, 39)");
      expect(getInk(1)).toBe("rgb(37, 99, 235)");
      expect(getInk(2)).toBe("rgb(220, 38, 38)");
    } finally {
      spy.mockRestore();
    }
  });
});
