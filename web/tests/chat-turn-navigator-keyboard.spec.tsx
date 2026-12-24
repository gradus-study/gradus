import { fireEvent, render, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { TurnNavigator } from "@/components/chat/home/TurnNavigator";
import type { ChatOutlineEntry } from "@/lib/chat-outline";
import { initI18n } from "@/i18n/init";

initI18n("en");

function rect(top: number): DOMRect {
  return {
    top,
    bottom: top + 20,
    left: 0,
    right: 100,
    width: 100,
    height: 20,
    x: 0,
    y: top,
    toJSON: () => ({}),
  } as DOMRect;
}

const entry = (
  key: string,
  overrides: Partial<ChatOutlineEntry> = {},
): ChatOutlineEntry => ({
  key,
  messageId: Number(key.slice(1)),
  index: 0,
  ordinal: 1,
  title: key,
  reply: "",
  weight: 0.5,
  ...overrides,
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("turn navigator keyboard with card ticks", () => {
  it("Alt+arrows from an active practice tick reach the questions on either side", async () => {
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      configurable: true,
      writable: true,
      value: vi.fn(),
    });
    const container = document.createElement("div");
    container.getBoundingClientRect = () => rect(0);
    for (const [key, top] of [
      ["m1", 10],
      ["m2", 100],
      ["m3", 400],
    ] as const) {
      const row = document.createElement("div");
      row.dataset.turnKey = key;
      row.getBoundingClientRect = () => rect(top);
      container.appendChild(row);
    }

    // Run the rail's coalesced measurement immediately. The active line is at
    // 140px, so this stops on the practice tick attached to row m2.
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      callback(0);
      return 1;
    });
    vi.stubGlobal("cancelAnimationFrame", () => undefined);
    const onJump = vi.fn();
    const onJumpToBottom = vi.fn();
    const { container: rendered } = render(
      <TurnNavigator
        entries={[
          entry("m1", { title: "First question" }),
          entry("m2", { kind: "card", tickKey: "m2:card", title: "Practice" }),
          entry("m3", { title: "Second question", ordinal: 2 }),
        ]}
        scrollRootRef={{ current: container }}
        onJump={onJump}
        onJumpToBottom={onJumpToBottom}
      />,
    );
    await waitFor(() =>
      expect(rendered.querySelector('[data-tick="m2:card"]')).toHaveAttribute(
        "aria-current",
        "true",
      ),
    );
    fireEvent.keyDown(window, { key: "ArrowUp", altKey: true });
    expect(onJump).toHaveBeenLastCalledWith("m1");
    fireEvent.keyDown(window, { key: "ArrowDown", altKey: true });
    expect(onJump).toHaveBeenLastCalledWith("m3");
    expect(onJumpToBottom).not.toHaveBeenCalled();

    fireEvent.click(rendered.querySelector('[data-tick="m2:card"]')!);
    expect(onJump).toHaveBeenLastCalledWith("m2");
    fireEvent.focus(rendered.querySelector('[data-tick="m3"]')!);
    expect(rendered).toHaveTextContent("2/2");
  });

  it("lights a final grade tick and Alt+Down returns to the live end", async () => {
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      configurable: true,
      writable: true,
      value: vi.fn(),
    });
    const container = document.createElement("div");
    container.getBoundingClientRect = () => rect(0);
    for (const [key, top] of [
      ["m1", 10],
      ["m3", 50],
      ["m4", 100],
    ] as const) {
      const row = document.createElement("div");
      row.dataset.turnKey = key;
      row.getBoundingClientRect = () => rect(top);
      container.appendChild(row);
    }
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      callback(0);
      return 1;
    });
    vi.stubGlobal("cancelAnimationFrame", () => undefined);

    const onJump = vi.fn();
    const onJumpToBottom = vi.fn();
    const { container: rendered } = render(
      <TurnNavigator
        entries={[
          entry("m1", { title: "First question" }),
          entry("m3", { title: "Second question", ordinal: 2 }),
          entry("m4:card", { kind: "card", tickKey: "m4:card", title: "Grade" }),
        ]}
        scrollRootRef={{ current: container }}
        onJump={onJump}
        onJumpToBottom={onJumpToBottom}
      />,
    );
    await waitFor(() =>
      expect(rendered.querySelector('[data-tick="m4:card"]')).toHaveAttribute(
        "aria-current",
        "true",
      ),
    );
    fireEvent.keyDown(window, { key: "ArrowUp", altKey: true });
    expect(onJump).toHaveBeenLastCalledWith("m3");
    fireEvent.keyDown(window, { key: "ArrowDown", altKey: true });
    expect(onJumpToBottom).toHaveBeenCalledOnce();
    fireEvent.click(rendered.querySelector('[data-tick="m4:card"]')!);
    expect(onJump).toHaveBeenLastCalledWith("m4");
  });

  it("handles turn keys containing CSS selector special characters without throwing", async () => {
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      configurable: true,
      writable: true,
      value: vi.fn(),
    });
    const specialKey = 'm"1\\][foo]';
    const container = document.createElement("div");
    container.getBoundingClientRect = () => rect(0);
    for (const [key, top] of [
      ["m0", 10],
      [specialKey, 100],
      ["m3", 400],
    ] as const) {
      const row = document.createElement("div");
      row.dataset.turnKey = key;
      row.getBoundingClientRect = () => rect(top);
      container.appendChild(row);
    }

    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      callback(0);
      return 1;
    });
    vi.stubGlobal("cancelAnimationFrame", () => undefined);

    const { container: rendered } = render(
      <TurnNavigator
        entries={[
          entry("m0", { messageId: 0, title: "First" }),
          entry(specialKey, { messageId: 1, title: "Special key" }),
          entry("m3", { messageId: 3, title: "Third" }),
        ]}
        scrollRootRef={{ current: container }}
        onJump={vi.fn()}
        onJumpToBottom={vi.fn()}
      />,
    );

    await waitFor(() => {
      const ticks = [...rendered.querySelectorAll<HTMLElement>("[data-tick]")];
      expect(ticks[1]).toHaveAttribute("aria-current", "true");
    });
  });

  it("escapes control characters including newlines in fallback when CSS.escape is unavailable", async () => {
    vi.stubGlobal("CSS", undefined);
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      configurable: true,
      writable: true,
      value: vi.fn(),
    });
    const newlineKey = 'm1\n"\\foo';
    const container = document.createElement("div");
    container.getBoundingClientRect = () => rect(0);
    for (const [key, top] of [
      ["m0", 10],
      [newlineKey, 100],
      ["m3", 400],
    ] as const) {
      const row = document.createElement("div");
      row.dataset.turnKey = key;
      row.getBoundingClientRect = () => rect(top);
      container.appendChild(row);
    }

    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      callback(0);
      return 1;
    });
    vi.stubGlobal("cancelAnimationFrame", () => undefined);

    const { container: rendered } = render(
      <TurnNavigator
        entries={[
          entry("m0", { messageId: 0, title: "First" }),
          entry(newlineKey, { messageId: 1, title: "Newline key" }),
          entry("m3", { messageId: 3, title: "Third" }),
        ]}
        scrollRootRef={{ current: container }}
        onJump={vi.fn()}
        onJumpToBottom={vi.fn()}
      />,
    );

    await waitFor(() => {
      const ticks = [...rendered.querySelectorAll<HTMLElement>("[data-tick]")];
      expect(ticks[1]).toHaveAttribute("aria-current", "true");
    });
    vi.unstubAllGlobals();
  });

  it("matches turn keys containing NUL (\\u0000) without CSS selector replacement", async () => {
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      configurable: true,
      writable: true,
      value: vi.fn(),
    });
    const nulKey = 'm1\u0000\n"\\foo';
    const container = document.createElement("div");
    container.getBoundingClientRect = () => rect(0);
    for (const [key, top] of [
      ["m0", 10],
      [nulKey, 100],
      ["m3", 400],
    ] as const) {
      const row = document.createElement("div");
      row.dataset.turnKey = key;
      row.getBoundingClientRect = () => rect(top);
      container.appendChild(row);
    }

    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      callback(0);
      return 1;
    });
    vi.stubGlobal("cancelAnimationFrame", () => undefined);

    const { container: rendered } = render(
      <TurnNavigator
        entries={[
          entry("m0", { messageId: 0, title: "First" }),
          entry(nulKey, { messageId: 1, title: "NUL key" }),
          entry("m3", { messageId: 3, title: "Third" }),
        ]}
        scrollRootRef={{ current: container }}
        onJump={vi.fn()}
        onJumpToBottom={vi.fn()}
      />,
    );

    await waitFor(() => {
      const ticks = [...rendered.querySelectorAll<HTMLElement>("[data-tick]")];
      expect(ticks[1]).toHaveAttribute("aria-current", "true");
    });
  });
});
