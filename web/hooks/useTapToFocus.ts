// MIT-licensed project file (not derived from DeepTutor sources).

"use client";

import { useEffect } from "react";

/** Event a tap-focus container dispatches on its field after focusing it. */
export const TAP_FOCUS_EVENT = "app:tapfocus";

export interface TapFocusDetail {
  /** Viewport coordinates of the finger when it lifted. */
  x: number;
  y: number;
  /** The finger landed on the field's text, not on padding around it. */
  onText: boolean;
}

/** A touch longer than this is a long press (selection, magnifier): left native. */
const LONG_PRESS_MS = 450;
/** A touch that moved farther than this is a scroll or a drag: left native. */
const TAP_SLOP_PX = 10;
/**
 * How long a field may hold focus with the keyboard still down before it is
 * released. A tap opens the keyboard about 0.15 s after focus.
 */
const KEYBOARD_GRACE_MS = 600;
/** Focus this soon after the user touched or clicked the composer is theirs. */
const USER_FOCUS_WINDOW_MS = 1000;

const INTERACTIVE =
  "button, a, input, select, textarea, label, [role=button], [role=option], [role=menuitem], [role=listbox]";

function isIOS(): boolean {
  const ua = navigator.userAgent;
  return (
    /iP(hone|ad|od)/.test(ua) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1)
  );
}

function fieldFor(target: EventTarget | null): HTMLElement | null {
  if (!(target instanceof Element)) return null;
  if (target.closest(INTERACTIVE)) return null;
  const container = target.closest("[data-tap-focus]");
  return container?.querySelector<HTMLElement>("[contenteditable='true']") ?? null;
}

/**
 * Focuses a composer from a tap without letting iOS scroll the page.
 *
 * When iOS opens the keyboard for a natively focused field it scrolls the page
 * to bring the caret into view, about 0.1 s after the keyboard appears. The
 * shell is already resized to the visible area by then, so the scroll is only
 * a jolt: the header leaves the screen and comes back. A focus call
 * with `preventScroll` opens the keyboard without that scroll.
 *
 * While the keyboard is down, a plain tap inside a `[data-tap-focus]`
 * container (outside its buttons and controls) is taken over: the native tap
 * is cancelled, the container's editable field is focused with
 * `preventScroll`, and {@link TAP_FOCUS_EVENT} is dispatched on the field so
 * it can put the caret where the finger was. Long presses, drags and taps with
 * the keyboard up stay native.
 *
 * Code also focuses the composer with no keyboard: autofocus on load, a side
 * panel handing focus back, a menu returning focus after a choice. A field
 * left focused that way breaks the next tap: iOS opens no keyboard for a
 * programmatic focus of it, even after a blur, and its own tap on it may
 * scroll the page. So a field that code focused, with no finger down, that
 * still has no keyboard {@link KEYBOARD_GRACE_MS} later is released; the next
 * tap is then an ordinary one. Focus the user gave (a touch or click on the
 * composer just before, including VoiceOver's activation) is never released,
 * and neither is any focus once a hardware keyboard or a fine pointer is in
 * use: there a focused field without an on-screen keyboard is normal. If a
 * tap does land on a still focused field, it is left native.
 */
export function useTapToFocus(enabled: boolean): void {
  useEffect(() => {
    if (!enabled || typeof window === "undefined" || !isIOS()) return;
    const root = document.documentElement;
    const keyboardOpen = () => root.getAttribute("data-keyboard") === "open";
    let start: { x: number; y: number; time: number } | null = null;
    let touching = false;
    let graceTimer: number | null = null;
    let lastComposerInteraction = Number.NEGATIVE_INFINITY;
    let hardwareKeyboard = false;
    const finePointer =
      typeof window.matchMedia === "function" &&
      window.matchMedia("(any-pointer: fine)").matches;
    // Only a touch or click on the field or its padding counts: a button in the
    // composer (persona, language) opens a menu that hands focus back later.
    const onInteraction = (event: Event) => {
      if (fieldFor(event.target)) lastComposerInteraction = performance.now();
    };
    // Keys arriving with no on-screen keyboard come from a hardware keyboard.
    const onKeyDown = () => {
      if (!keyboardOpen()) hardwareKeyboard = true;
    };
    const clearGrace = () => {
      if (graceTimer !== null) window.clearTimeout(graceTimer);
      graceTimer = null;
    };
    const releaseWithoutKeyboard = (field: HTMLElement) => {
      graceTimer = null;
      if (document.activeElement !== field || keyboardOpen()) return;
      if (touching) {
        graceTimer = window.setTimeout(() => releaseWithoutKeyboard(field), KEYBOARD_GRACE_MS);
        return;
      }
      field.blur();
    };
    const onFocusIn = (event: FocusEvent) => {
      clearGrace();
      if (keyboardOpen() || hardwareKeyboard || finePointer) return;
      if (performance.now() - lastComposerInteraction < USER_FOCUS_WINDOW_MS) return;
      if (!(event.target instanceof HTMLElement)) return;
      const field = event.target;
      if (field.getAttribute("contenteditable") !== "true" || !field.closest("[data-tap-focus]")) return;
      graceTimer = window.setTimeout(() => releaseWithoutKeyboard(field), KEYBOARD_GRACE_MS);
    };

    const onTouchStart = (event: TouchEvent) => {
      start = null;
      touching = true;
      onInteraction(event);
      if (event.touches.length !== 1 || keyboardOpen()) return;
      const field = fieldFor(event.target);
      if (!field || document.activeElement === field) return;
      const touch = event.touches[0];
      start = { x: touch.clientX, y: touch.clientY, time: event.timeStamp };
    };

    const onTouchEnd = (event: TouchEvent) => {
      touching = event.touches.length > 0;
      const began = start;
      start = null;
      if (!began || keyboardOpen() || !event.cancelable) return;
      const touch = event.changedTouches[0];
      if (!touch) return;
      if (
        event.timeStamp - began.time > LONG_PRESS_MS ||
        Math.hypot(touch.clientX - began.x, touch.clientY - began.y) > TAP_SLOP_PX
      ) {
        return;
      }
      const field = fieldFor(event.target);
      if (!field) return;
      event.preventDefault();
      field.focus({ preventScroll: true });
      const detail: TapFocusDetail = {
        x: touch.clientX,
        y: touch.clientY,
        onText: event.target instanceof Node && field.contains(event.target),
      };
      field.dispatchEvent(new CustomEvent(TAP_FOCUS_EVENT, { detail }));
    };

    const onTouchCancel = (event: TouchEvent) => {
      start = null;
      touching = event.touches.length > 0;
    };

    document.addEventListener("touchstart", onTouchStart, { capture: true, passive: true });
    document.addEventListener("touchend", onTouchEnd, { capture: true, passive: false });
    document.addEventListener("touchcancel", onTouchCancel, { capture: true });
    document.addEventListener("mousedown", onInteraction, true);
    document.addEventListener("click", onInteraction, true);
    document.addEventListener("keydown", onKeyDown, true);
    document.addEventListener("focusin", onFocusIn);
    document.addEventListener("focusout", clearGrace);
    return () => {
      clearGrace();
      document.removeEventListener("mousedown", onInteraction, true);
      document.removeEventListener("click", onInteraction, true);
      document.removeEventListener("keydown", onKeyDown, true);
      document.removeEventListener("focusin", onFocusIn);
      document.removeEventListener("focusout", clearGrace);
      document.removeEventListener("touchstart", onTouchStart, { capture: true });
      document.removeEventListener("touchend", onTouchEnd, { capture: true });
      document.removeEventListener("touchcancel", onTouchCancel, { capture: true });
    };
  }, [enabled]);
}
