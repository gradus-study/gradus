import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ChatFindBar } from "@/components/chat/home/ChatFindBar";
import type { MessageItem } from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";

initI18n("en");

const messages: MessageItem[] = [
  { id: 1, role: "user", content: "Alpha **one**", parentMessageId: null },
  { id: 2, role: "assistant", content: "Beta reply", parentMessageId: 1 },
  { id: 3, role: "user", content: "Alpha two", parentMessageId: 2 },
  { id: 4, role: "assistant", content: "Gamma reply", parentMessageId: 3 },
];

function openBar() {
  const onClose = vi.fn();
  const onJump = vi.fn();
  const view = render(
    <ChatFindBar
      messages={messages}
      onClose={onClose}
      onJump={onJump}
    />,
  );
  return { ...view, onClose, onJump };
}

describe("chat find bar", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("announces the shared match counter politely as it changes", async () => {
    const user = userEvent.setup();
    openBar();
    const counter = screen.getByTestId("chat-find-counter");
    expect(counter).toHaveAttribute("aria-live", "polite");
    expect(counter).toHaveTextContent("0/0");
    await user.type(
      screen.getByRole("searchbox", { name: "Find in this conversation" }),
      "alpha",
    );
    expect(counter).toHaveTextContent("1/2");
    expect(counter).toHaveAttribute("aria-live", "polite");
  });

  it("counts matching messages and jumps to the first one", async () => {
    const user = userEvent.setup();
    const { onJump } = openBar();
    await user.type(
      screen.getByRole("searchbox", { name: "Find in this conversation" }),
      "alpha",
    );
    expect(screen.getByTestId("chat-find-counter")).toHaveTextContent("1/2");
    expect(onJump).toHaveBeenLastCalledWith("m1");
  });

  it("steps forward and back with wraparound", async () => {
    const user = userEvent.setup();
    const { onJump } = openBar();
    await user.type(
      screen.getByRole("searchbox", { name: "Find in this conversation" }),
      "alpha",
    );
    await user.click(screen.getByRole("button", { name: "Next match" }));
    expect(screen.getByTestId("chat-find-counter")).toHaveTextContent("2/2");
    expect(onJump).toHaveBeenLastCalledWith("m3");
    await user.click(screen.getByRole("button", { name: "Next match" }));
    expect(screen.getByTestId("chat-find-counter")).toHaveTextContent("1/2");
    expect(onJump).toHaveBeenLastCalledWith("m1");
    await user.click(screen.getByRole("button", { name: "Previous match" }));
    expect(screen.getByTestId("chat-find-counter")).toHaveTextContent("2/2");
    expect(onJump).toHaveBeenLastCalledWith("m3");
  });

  it("closes on Escape and reports no matches cleanly", async () => {
    const user = userEvent.setup();
    const { onClose, onJump } = openBar();
    const input = screen.getByRole("searchbox", {
      name: "Find in this conversation",
    });
    await user.type(input, "nothing here");
    onJump.mockClear();
    expect(screen.getByTestId("chat-find-counter")).toHaveTextContent("0/0");
    expect(onJump).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: "Escape" });
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("refocuses the query on a new open request while already open", () => {
    const view = render(
      <ChatFindBar
        messages={messages}
        onJump={() => {}}
        onClose={() => {}}
        focusRequest={0}
      />,
    );
    const input = screen.getByRole("searchbox", {
      name: "Find in this conversation",
    });
    expect(input).toHaveFocus();

    input.blur();
    expect(input).not.toHaveFocus();

    view.rerender(
      <ChatFindBar
        messages={messages}
        onJump={() => {}}
        onClose={() => {}}
        focusRequest={1}
      />,
    );
    expect(input).toHaveFocus();
  });

  it("throttles searchable text while a reply streams", () => {
    vi.useFakeTimers();
    const view = render(
      <ChatFindBar
        messages={messages}
        onJump={() => {}}
        onClose={() => {}}
      />,
    );
    const input = screen.getByRole("searchbox", {
      name: "Find in this conversation",
    });
    fireEvent.change(input, { target: { value: "streaming" } });
    expect(screen.getByTestId("chat-find-counter")).toHaveTextContent("0/0");

    view.rerender(
      <ChatFindBar
        messages={[
          ...messages,
          {
            id: 5,
            role: "assistant",
            content: "Streaming now",
            parentMessageId: 4,
          },
        ]}
        onJump={() => {}}
        onClose={() => {}}
      />,
    );
    // A token arrived, but the whole branch is not flattened for each one.
    expect(screen.getByTestId("chat-find-counter")).toHaveTextContent("0/0");

    act(() => {
      vi.advanceTimersByTime(200);
    });
    expect(screen.getByTestId("chat-find-counter")).toHaveTextContent("1/1");
  });
});
