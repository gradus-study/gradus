// MIT-licensed project file (not derived from DeepTutor sources).
import { act, renderHook } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useChatTurnJump, type TurnRevealHandle } from "@/hooks/useChatTurnJump";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("useChatTurnJump", () => {
  it("retries across animation frames when the revealed turn mounts one frame later", () => {
    const container = document.createElement("div");
    const scrollTo = vi.fn();
    container.scrollTo = scrollTo;
    container.getBoundingClientRect = () =>
      ({ top: 0, bottom: 500, left: 0, right: 500, width: 500, height: 500, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;

    const rafQueue: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      rafQueue.push(cb);
      return rafQueue.length;
    });
    vi.stubGlobal("cancelAnimationFrame", vi.fn());

    const shouldAutoScrollRef = { current: true };
    const revealTurn = vi.fn();

    const { result } = renderHook(() => {
      const containerRef = useRef<HTMLElement | null>(container);
      const listRef = useRef<TurnRevealHandle | null>({ revealTurn });
      return useChatTurnJump({
        containerRef,
        shouldAutoScrollRef,
        listRef,
        topOffset: 16,
      });
    });

    act(() => {
      result.current("m1");
    });

    expect(revealTurn).toHaveBeenCalledWith("m1");
    expect(shouldAutoScrollRef.current).toBe(false);
    expect(scrollTo).not.toHaveBeenCalled();
    expect(rafQueue.length).toBeGreaterThan(0);

    // Mount the target row before the next animation frame fires.
    const row = document.createElement("div");
    row.dataset.turnKey = "m1";
    row.getBoundingClientRect = () =>
      ({ top: 120, bottom: 160, left: 0, right: 500, width: 500, height: 40, x: 0, y: 120, toJSON: () => ({}) }) as DOMRect;
    container.appendChild(row);

    act(() => {
      const cb = rafQueue.shift();
      cb?.(16);
    });

    expect(scrollTo).toHaveBeenCalledWith({
      top: 104,
      behavior: "smooth",
    });
  });
});
