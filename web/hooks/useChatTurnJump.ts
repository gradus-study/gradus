"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useCallback, useEffect, useRef, useState } from "react";
import type React from "react";

import { scrollToChatTurn } from "@/lib/chat-outline";

export interface TurnRevealHandle {
  /** Reveal an unmounted earlier turn so `[data-turn-key]` enters the DOM. */
  revealTurn: (key: string) => void;
}

/**
 * Jump to a turn by key, revealing any unmounted tail-deferred rows in
 * `ChatMessageList` first and retrying the scroll after commit.
 */
export function useChatTurnJump({
  containerRef,
  shouldAutoScrollRef,
  listRef,
  topOffset,
  flash = false,
}: {
  containerRef: React.RefObject<HTMLElement | null>;
  shouldAutoScrollRef: React.MutableRefObject<boolean>;
  listRef: React.RefObject<TurnRevealHandle | null>;
  topOffset: number;
  flash?: boolean;
}) {
  const pendingJumpKeyRef = useRef<string | null>(null);
  const [jumpVersion, setJumpVersion] = useState(0);

  const jumpToTurn = useCallback(
    (key: string) => {
      const container = containerRef.current;
      if (scrollToChatTurn(container, key, { topOffset, flash })) {
        // Release the streaming pin: otherwise the next content delta snaps
        // the reader straight back to the bottom they just left.
        shouldAutoScrollRef.current = false;
        pendingJumpKeyRef.current = null;
      } else if (container) {
        // Row may still be unrevealed by incremental tail rendering; ask
        // ChatMessageList to reveal earlier rows and retry once committed.
        shouldAutoScrollRef.current = false;
        listRef.current?.revealTurn(key);
        pendingJumpKeyRef.current = key;
        setJumpVersion((v) => v + 1);
      }
    },
    [containerRef, flash, listRef, shouldAutoScrollRef, topOffset],
  );

  useEffect(() => {
    const key = pendingJumpKeyRef.current;
    if (!key) return;
    const container = containerRef.current;
    if (scrollToChatTurn(container, key, { topOffset, flash })) {
      pendingJumpKeyRef.current = null;
      shouldAutoScrollRef.current = false;
      return;
    }
    if (typeof requestAnimationFrame !== "function") {
      pendingJumpKeyRef.current = null;
      return;
    }
    // If the revealed row has not settled in the DOM yet, wait up to two
    // animation frames before giving up.
    let cancelled = false;
    let rafId = 0;
    let remainingFrames = 2;
    const retry = () => {
      if (cancelled || pendingJumpKeyRef.current !== key) return;
      if (scrollToChatTurn(containerRef.current, key, { topOffset, flash })) {
        pendingJumpKeyRef.current = null;
        shouldAutoScrollRef.current = false;
        return;
      }
      remainingFrames -= 1;
      if (remainingFrames > 0) {
        rafId = requestAnimationFrame(retry);
      } else {
        pendingJumpKeyRef.current = null;
      }
    };
    rafId = requestAnimationFrame(retry);
    return () => {
      cancelled = true;
      cancelAnimationFrame?.(rafId);
    };
  }, [containerRef, flash, jumpVersion, shouldAutoScrollRef, topOffset]);

  return jumpToTurn;
}
