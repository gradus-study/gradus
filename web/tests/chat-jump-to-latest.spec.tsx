// Modified by the Gradus project, 2026.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { ArrowDown } from "lucide-react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { useChatAutoScroll } from "@/hooks/useChatAutoScroll";
import { IconButton } from "@/shared/ui/IconButton";

let height: number;
let top: number;
let frames: Map<number, FrameRequestCallback>;
let nextFrame: number;
let mutations: Array<() => void>;
let resizes: Array<() => void>;

function flushLayout() {
  act(() => {
    mutations.forEach((callback) => callback());
    resizes.forEach((callback) => callback());
    const pending = [...frames.values()];
    frames.clear();
    pending.forEach((callback) => callback(performance.now()));
  });
}

function Harness() {
  const { containerRef, handleScroll, isAtBottom } = useChatAutoScroll({
    hasMessages: true,
    isStreaming: true,
    composerHeight: 0,
    messageCount: 2,
    lastMessageContent: "Reply",
  });
  return (
    <div data-testid="scroll" onScroll={handleScroll} ref={containerRef}>
      <p>Question</p>
      <p>Reply</p>
      {!isAtBottom ? (
        <IconButton
          label="Jump to latest"
          icon={<ArrowDown aria-hidden="true" />}
          size="sm"
        />
      ) : null}
    </div>
  );
}

beforeEach(() => {
  height = 1000;
  top = 800;
  nextFrame = 0;
  frames = new Map();
  mutations = [];
  resizes = [];
  vi.spyOn(Element.prototype, "clientHeight", "get").mockReturnValue(200);
  vi.spyOn(Element.prototype, "scrollHeight", "get").mockImplementation(() => height);
  vi.spyOn(Element.prototype, "scrollTop", "get").mockImplementation(() => top);
  vi.spyOn(Element.prototype, "scrollTop", "set").mockImplementation((value) => {
    top = Math.max(0, Math.min(value, height - 200));
  });
  vi.useFakeTimers();
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
    frames.set(++nextFrame, callback);
    return nextFrame;
  });
  vi.stubGlobal("cancelAnimationFrame", (id: number) => frames.delete(id));
  vi.stubGlobal(
    "MutationObserver",
    class {
      callback: () => void;
      constructor(callback: () => void) {
        this.callback = callback;
      }
      observe() {
        mutations.push(this.callback);
      }
      disconnect() {
        mutations = mutations.filter((callback) => callback !== this.callback);
      }
    },
  );
  vi.stubGlobal(
    "ResizeObserver",
    class {
      callback: () => void;
      constructor(callback: () => void) {
        this.callback = callback;
      }
      observe() {
        resizes.push(this.callback);
      }
      unobserve() {}
      disconnect() {
        resizes = resizes.filter((callback) => callback !== this.callback);
      }
    },
  );
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("offers a jump to latest only while the reader is scrolled away from the bottom", () => {
  render(<Harness />);
  flushLayout();
  expect(screen.queryByLabelText("Jump to latest")).toBeNull();

  top = 400;
  fireEvent.scroll(screen.getByTestId("scroll"));
  const jump = screen.getByLabelText("Jump to latest");
  expect(jump).toHaveAccessibleName("Jump to latest");
  // The control is icon-only: its label belongs to the tooltip and
  // aria-label, not to visible text.
  expect(jump).toHaveTextContent("");

  top = 800;
  fireEvent.scroll(screen.getByTestId("scroll"));
  expect(screen.queryByLabelText("Jump to latest")).toBeNull();
});
