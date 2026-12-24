"use client";
// Modified by the Gradus project, 2026.

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { CHAT_SCROLL_CANCEL_EVENT } from "@/lib/chat-outline";

interface AutoScrollOptions {
  hasMessages: boolean;
  isStreaming: boolean;
  composerHeight: number;
  messageCount: number;
  lastMessageContent?: string;
  lastEventCount?: number;
}

/** Follow layout changes until the reader intentionally leaves the live end.
 * Observe content size, not an arbitrary post-stream timeout: markdown, images
 * and disclosure animations can settle independently of the transport.
 * While the hook owns the pin the scroll root keeps overflow-anchor: none so
 * the browser cannot compete with it; once the reader owns the position the
 * anchor is handed back. See ``syncScrollAnchoring``.
 */
export function useChatAutoScroll({
  hasMessages, isStreaming, composerHeight, messageCount,
  lastMessageContent, lastEventCount,
}: AutoScrollOptions) {
  const containerRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const shouldAutoScrollRef = useRef(true);
  const positionRef = useRef({ top: 0, height: 0, viewport: 0 });
  /** Render-visible form of "the live end is on screen". */
  const [isAtBottom, setIsAtBottom] = useState(true);

  const rememberPosition = useCallback((container: HTMLDivElement) => {
    positionRef.current = {
      top: container.scrollTop,
      height: container.scrollHeight,
      viewport: container.clientHeight,
    };
  }, []);

  /**
   * The CSS contract keeps `overflow-anchor: none` on the scroll root so the
   * browser cannot fight the auto-scroll pin. That has a cost once the reader
   * owns the position: rows above the viewport still carry a
   * `content-visibility: auto` height estimate until they render, and when a
   * real height replaces an estimate the text under the cursor jumps. Hand
   * native anchoring back only while following is off; re-pinning turns it
   * off again before the next streamed delta grows the live row.
   */
  const syncScrollAnchoring = useCallback(() => {
    const container = containerRef.current;
    if (!container) return;
    container.style.overflowAnchor = shouldAutoScrollRef.current
      ? "none"
      : "auto";
  }, []);

  const pinToBottom = useCallback(() => {
    const container = containerRef.current;
    if (!container) return;
    // Any in-flight jump correction must yield: this call owns the scroll now.
    container.dispatchEvent(new CustomEvent(CHAT_SCROLL_CANCEL_EVENT));
    container.scrollTop = container.scrollHeight;
    container.style.overflowAnchor = "none";
    rememberPosition(container);
  }, [rememberPosition]);

  useLayoutEffect(() => {
    if (hasMessages && shouldAutoScrollRef.current) pinToBottom();
  }, [pinToBottom, hasMessages, isStreaming, messageCount,
    lastMessageContent, lastEventCount, composerHeight]);

  const handleScroll = useCallback(() => {
    const container = containerRef.current;
    if (!container) return;
    const previous = positionRef.current;
    // The browser clamps scrollTop when content shrinks. That is not a user
    // gesture. Growth never moves it (overflow-anchor: none), so whatever the
    // layout did, the position without the reader is at most the new maximum.
    // Comparing against that keeps a scrollbar drag during streaming, when the
    // reply grows between the drag and its scroll event, a gesture (#2072).
    const max = Math.max(0, container.scrollHeight - container.clientHeight);
    const expected = Math.min(previous.top, max);
    const remaining = container.scrollHeight - container.scrollTop - container.clientHeight;
    setIsAtBottom(remaining < 80);
    if (remaining < 80 && (shouldAutoScrollRef.current || container.scrollTop > expected + 4)) {
      shouldAutoScrollRef.current = true;
    }
    else if (container.scrollTop < expected - 4) shouldAutoScrollRef.current = false;
    syncScrollAnchoring();
    rememberPosition(container);
  }, [rememberPosition, syncScrollAnchoring]);

  useEffect(() => {
    if (!hasMessages) return;
    const container = containerRef.current;
    if (!container) return;
    let rafId = 0;
    const schedule = () => {
      if (rafId) return;
      rafId = requestAnimationFrame(() => {
        rafId = 0;
        if (shouldAutoScrollRef.current) pinToBottom();
        else {
          syncScrollAnchoring();
          rememberPosition(container);
        }
      });
    };
    // A scrollport's own box does not grow with scrollHeight. Observe its
    // content children too: main chat has a wrapper, PartnerChat has rows.
    const observed = new Set<Element>();
    const resize = new ResizeObserver(schedule);
    const observeContent = () => {
      const targets = new Set<Element>([container, ...container.children]);
      for (const target of observed) {
        if (!targets.has(target)) { resize.unobserve(target); observed.delete(target); }
      }
      for (const target of targets) {
        if (!observed.has(target)) { resize.observe(target); observed.add(target); }
      }
      schedule();
    };
    const mutations = new MutationObserver(observeContent);
    mutations.observe(container, { childList: true, subtree: true });
    container.addEventListener("load", schedule, true);
    observeContent();

    const release = () => {
      shouldAutoScrollRef.current = false;
      syncScrollAnchoring();
    };
    const onWheel = (event: WheelEvent) => { if (event.deltaY < 0) release(); };
    let touchY = 0;
    const onTouchStart = (event: TouchEvent) => { touchY = event.touches[0]?.clientY ?? 0; };
    const onTouchMove = (event: TouchEvent) => {
      const y = event.touches[0]?.clientY ?? 0;
      if (y - touchY > 4) release();
      touchY = y;
    };
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target;
      if (target instanceof Element && target.closest("input,textarea,[contenteditable='true']")) return;
      if (["ArrowUp", "PageUp", "Home"].includes(event.key) || (event.key === " " && event.shiftKey)) release();
    };
    const onPointerDown = (event: PointerEvent) => {
      // Opening a trace/citation is deliberate browsing, not late model output.
      // Sending/answering re-arms follow at the existing caller-owned boundary.
      const target = event.target;
      if (target instanceof Element && target.closest("button,a,summary,[role='button']")) release();
    };
    container.addEventListener("wheel", onWheel, { passive: true });
    container.addEventListener("touchstart", onTouchStart, { passive: true });
    container.addEventListener("touchmove", onTouchMove, { passive: true });
    container.addEventListener("keydown", onKeyDown);
    container.addEventListener("pointerdown", onPointerDown, true);
    return () => {
      resize.disconnect(); mutations.disconnect();
      container.removeEventListener("load", schedule, true);
      container.removeEventListener("wheel", onWheel);
      container.removeEventListener("touchstart", onTouchStart);
      container.removeEventListener("touchmove", onTouchMove);
      container.removeEventListener("keydown", onKeyDown);
      container.removeEventListener("pointerdown", onPointerDown, true);
      if (rafId) cancelAnimationFrame(rafId);
    };
  }, [hasMessages, pinToBottom, rememberPosition, syncScrollAnchoring]);

  const scrollToBottom = useCallback((_behavior: ScrollBehavior) => {
    void _behavior;
    pinToBottom();
    setIsAtBottom(true);
  }, [pinToBottom]);

  return {
    containerRef,
    endRef,
    shouldAutoScrollRef,
    isAtBottom,
    scrollToBottom,
    handleScroll,
  };
}
