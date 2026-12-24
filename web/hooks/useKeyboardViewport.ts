// MIT-licensed project file (not derived from DeepTutor sources).

"use client";

import { useEffect } from "react";

/**
 * How much shorter than the layout viewport the visual viewport must be before
 * we call it an on-screen keyboard. Safari's collapsing address bar also changes
 * the visual viewport, by well under this.
 */
const KEYBOARD_MIN_INSET_PX = 120;

/**
 * Follows the part of the page an on-screen keyboard leaves visible.
 *
 * `100dvh` accounts for browser chrome but not for the on-screen keyboard on
 * iOS: the layout viewport stays tall and the keyboard covers its bottom, so a
 * composer sized to the page ends up mid-screen with a gap above the keyboard,
 * or under it. `visualViewport` is the visible area, and it shrinks.
 *
 * While a keyboard is open this writes, on the root element:
 *
 * - `--app-vvh`: the visible area's height (consumed in CSS with a `100dvh`
 *   fallback, so nothing changes when unset).
 * - `--app-safe-bottom`: `0.5rem`, replacing the home-indicator inset that the
 *   keyboard already covers.
 * - `data-keyboard="open"`, so CSS locks `html`/`body` scroll and keeps the
 *   fixed phone shell sized to `--app-vvh` without translating it by
 *   `visualViewport.offsetTop`.
 *
 * While open, any non-zero `window.scrollY` is synchronously pinned back to
 * `(0, 0)` inside the `visualViewport` and `window` resize/scroll callbacks.
 * On `focusout`, if the next active element is not editable, keyboard state is
 * cleared immediately and a closing latch suppresses intermediate resizes until
 * `focusin` or full dismissal.
 */
function isEditableElement(el: Element | null): boolean {
  if (!el) return false;
  if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
    return true;
  }
  if (el instanceof HTMLElement) {
    if (el.isContentEditable) return true;
    const attr = el.getAttribute("contenteditable");
    if (attr === "" || attr === "true" || attr === "plaintext-only") {
      return true;
    }
  }
  return false;
}

function isScrollableOverflow(value: string): boolean {
  return value === "auto" || value === "scroll" || value === "overlay";
}

function canScrollAxis(el: Element, axis: "x" | "y", delta: number): boolean {
  const style = window.getComputedStyle(el);
  if (axis === "y") {
    if (!isScrollableOverflow(style.overflowY)) return false;
    if (el.scrollHeight <= el.clientHeight) return false;
    // Finger moving up (delta < 0) scrolls content down; finger moving down (delta > 0) scrolls up.
    if (delta < 0) return el.scrollHeight - el.clientHeight - el.scrollTop > 0.5;
    if (delta > 0) return el.scrollTop > 0.5;
    return false;
  }
  if (!isScrollableOverflow(style.overflowX)) return false;
  if (el.scrollWidth <= el.clientWidth) return false;
  if (delta < 0) return el.scrollWidth - el.clientWidth - el.scrollLeft > 0.5;
  if (delta > 0) return el.scrollLeft > 0.5;
  return false;
}

export function useKeyboardViewport(enabled: boolean): void {
  useEffect(() => {
    if (!enabled || typeof window === "undefined") return;
    const viewport = window.visualViewport;
    if (!viewport) return;
    const root = document.documentElement;
    let height = 0;
    let isOpen = false;
    let closingLatch = false;
    let focusOutTimer: number | null = null;
    let lastVvh = "";
    let locked = false;
    let lastTouchX: number | null = null;
    let lastTouchY: number | null = null;
    // Axis of the current gesture, fixed once the finger has moved a few
    // pixels so a diagonal drag doesn't flip between allowed and blocked.
    let gestureAxis: "x" | "y" | null = null;

    const resetTouch = () => {
      lastTouchX = null;
      lastTouchY = null;
      gestureAxis = null;
    };

    const onTouchStart = (event: TouchEvent) => {
      if (event.touches.length !== 1) {
        resetTouch();
        return;
      }
      lastTouchX = event.touches[0].clientX;
      lastTouchY = event.touches[0].clientY;
      gestureAxis = null;
    };

    const onTouchMove = (event: TouchEvent) => {
      // Let multi-touch gestures (pinch-zoom) pass through.
      if (event.touches.length !== 1) return;
      const touch = event.touches[0];
      const dx = lastTouchX === null ? 0 : touch.clientX - lastTouchX;
      const dy = lastTouchY === null ? 0 : touch.clientY - lastTouchY;
      lastTouchX = touch.clientX;
      lastTouchY = touch.clientY;

      if (gestureAxis === null && Math.max(Math.abs(dx), Math.abs(dy)) >= 3) {
        gestureAxis = Math.abs(dx) > Math.abs(dy) ? "x" : "y";
      }
      const axis: "x" | "y" =
        gestureAxis ?? (Math.abs(dx) > Math.abs(dy) ? "x" : "y");
      const delta = axis === "x" ? dx : dy;

      let node: Element | null =
        event.target instanceof Element
          ? event.target
          : event.target instanceof Node
            ? event.target.parentElement
            : null;

      while (node && node !== document.body && node !== document.documentElement) {
        if (delta === 0) {
          const style = window.getComputedStyle(node);
          if (
            isScrollableOverflow(style.overflowY) &&
            node.scrollHeight > node.clientHeight &&
            (node.scrollTop > 0.5 || node.scrollHeight - node.clientHeight - node.scrollTop > 0.5)
          ) {
            return;
          }
        } else if (canScrollAxis(node, axis, delta)) {
          return;
        }
        node = node.parentElement;
      }

      if (event.cancelable) event.preventDefault();
    };

    const lockScroll = () => {
      if (locked) return;
      locked = true;
      // html/body overflow is locked in CSS under [data-keyboard="open"], not
      // inline: Modal and pickers save and restore body.style.overflow
      // themselves, and interleaved inline restores could leave it locked.
      document.addEventListener("touchstart", onTouchStart, { passive: true });
      document.addEventListener("touchmove", onTouchMove, { passive: false });
      document.addEventListener("touchend", resetTouch, { passive: true });
      document.addEventListener("touchcancel", resetTouch, { passive: true });
    };

    const unlockScroll = () => {
      if (!locked) return;
      locked = false;
      document.removeEventListener("touchstart", onTouchStart);
      document.removeEventListener("touchmove", onTouchMove);
      document.removeEventListener("touchend", resetTouch);
      document.removeEventListener("touchcancel", resetTouch);
      resetTouch();
    };

    const clearFocusOutTimer = () => {
      if (focusOutTimer !== null) {
        window.clearTimeout(focusOutTimer);
        focusOutTimer = null;
      }
    };

    const clear = () => {
      const wasOpen = isOpen;
      isOpen = false;
      lastVvh = "";
      if (wasOpen || root.hasAttribute("data-keyboard")) {
        root.style.removeProperty("--app-vvh");
        root.style.removeProperty("--app-safe-bottom");
        root.removeAttribute("data-keyboard");
      }
      unlockScroll();
      if (wasOpen && (window.scrollY !== 0 || window.scrollX !== 0)) {
        window.scrollTo({ top: 0, left: 0, behavior: "instant" });
      }
    };

    const sync = (resized: boolean) => {
      const innerHeight = window.innerHeight;
      const vvHeight = viewport.height;
      const vvScale = viewport.scale;
      const inset = innerHeight - vvHeight;

      // Pinch-zoom also shrinks the visual viewport; it is not a keyboard.
      if (inset < KEYBOARD_MIN_INSET_PX || vvScale > 1.01) {
        if (inset < KEYBOARD_MIN_INSET_PX) {
          closingLatch = false;
        }
        clear();
        return;
      }
      if (closingLatch) return;

      if (resized || !isOpen) {
        height = vvHeight;
      }
      const nextVvh = `${Math.round(height)}px`;

      if (!isOpen) {
        isOpen = true;
        root.setAttribute("data-keyboard", "open");
        root.style.setProperty("--app-safe-bottom", "0.5rem");
        lockScroll();
      }
      if (nextVvh !== lastVvh) {
        lastVvh = nextVvh;
        root.style.setProperty("--app-vvh", nextVvh);
      }
      if (window.scrollY !== 0 || window.scrollX !== 0) {
        window.scrollTo({ top: 0, left: 0, behavior: "instant" });
      }
    };

    const onFocusIn = () => {
      closingLatch = false;
      // The keyboard may still be up (focus went to a button and came back,
      // or a script refocused the composer) without a new resize; re-read
      // the viewport now instead of waiting for one.
      sync(true);
    };

    const onFocusOut = () => {
      if (!isOpen) return;
      clearFocusOutTimer();
      focusOutTimer = window.setTimeout(() => {
        focusOutTimer = null;
        if (!isOpen || isEditableElement(document.activeElement)) return;
        closingLatch = true;
        clear();
      }, 0);
    };

    const onResize = () => sync(true);
    const onScroll = () => sync(false);

    sync(true);
    viewport.addEventListener("resize", onResize);
    viewport.addEventListener("scroll", onScroll);
    window.addEventListener("resize", onResize);
    window.addEventListener("scroll", onScroll, { passive: true });
    document.addEventListener("focusin", onFocusIn);
    document.addEventListener("focusout", onFocusOut);
    return () => {
      viewport.removeEventListener("resize", onResize);
      viewport.removeEventListener("scroll", onScroll);
      window.removeEventListener("resize", onResize);
      window.removeEventListener("scroll", onScroll);
      document.removeEventListener("focusin", onFocusIn);
      document.removeEventListener("focusout", onFocusOut);
      clearFocusOutTimer();
      clear();
    };
  }, [enabled]);
}
