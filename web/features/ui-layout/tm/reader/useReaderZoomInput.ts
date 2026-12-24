// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useLayoutEffect, useRef, type RefObject } from "react";

/**
 * How much wheel travel adds up to one zoom step.
 *
 * A mouse wheel notch reports ~100px in one event and must move exactly one
 * step. A trackpad pinch reports a stream of small deltas whose direction
 * flips with the fingers; accumulating them means a pinch walks through the
 * steps instead of jumping to the end of the range.
 */
const WHEEL_STEP_THRESHOLD = 50;

export interface CtrlWheelZoomOptions {
  targetRef: RefObject<HTMLElement | null>;
  enabled?: boolean;
  /** `direction` is +1 to zoom in and -1 to zoom out. */
  onStep: (direction: -1 | 1, event: WheelEvent) => void;
}

/**
 * Turns ctrl/meta + wheel inside `targetRef` into discrete zoom steps.
 *
 * The listener is registered imperatively because React's `onWheel` is
 * passive: it cannot cancel the browser's page zoom. It is bound to the whole
 * reader surface, not only the page column, so the gesture never falls
 * through to the browser and zooms the app itself; only a pointer outside the
 * reader keeps the browser's own zoom. A plain wheel is left untouched so the
 * reader keeps scrolling normally. Trackpad pinch arrives as ctrl+wheel and
 * follows the same accumulated path.
 *
 * The gesture is consumed in full: it is never also treated as a scroll, so
 * it cannot advance the page that the pointer was over.
 */
export function useCtrlWheelZoom({
  targetRef,
  enabled = true,
  onStep,
}: CtrlWheelZoomOptions): void {
  const onStepRef = useRef(onStep);
  useLayoutEffect(() => {
    onStepRef.current = onStep;
  }, [onStep]);

  useEffect(() => {
    const target = targetRef.current;
    if (!target || !enabled) return;
    let accumulated = 0;

    const onWheel = (event: WheelEvent) => {
      // On macOS the pinch gesture can also report the Meta key.
      if (!event.ctrlKey && !event.metaKey) return;
      // This gesture belongs to the reader, not to the page's zoom or scroll.
      event.preventDefault();
      if (event.deltaY === 0) return;
      // A line- or page-mode wheel only comes from a discrete mouse notch
      // (Firefox reports lines), so one event is exactly one step.
      if (event.deltaMode !== 0) {
        accumulated = 0;
        onStepRef.current(event.deltaY < 0 ? 1 : -1, event);
        return;
      }
      const delta = event.deltaY;
      // Turning the fingers around starts a new gesture rather than paying off
      // the previous direction's leftover travel.
      if (accumulated !== 0 && Math.sign(delta) !== Math.sign(accumulated)) {
        accumulated = 0;
      }
      accumulated += delta;
      if (Math.abs(accumulated) < WHEEL_STEP_THRESHOLD) return;
      accumulated = 0;
      onStepRef.current(delta < 0 ? 1 : -1, event);
    };

    target.addEventListener("wheel", onWheel, { passive: false });
    return () => target.removeEventListener("wheel", onWheel);
  }, [enabled, targetRef]);
}

export interface CtrlZoomKeyOptions {
  targetRef: RefObject<HTMLElement | null>;
  enabled?: boolean;
  onZoomIn: () => void;
  onZoomOut: () => void;
  /** Ctrl+0: fit-to-width for the original page, 100% for reflowed text. */
  onReset: () => void;
}

/**
 * Ctrl+= / Ctrl++ / Ctrl+- / Ctrl+0 while focus is inside the reader.
 *
 * Listening on the reader's own element is what scopes the shortcut: a
 * keydown with focus anywhere else never travels through it, so the browser
 * keeps its own zoom. The handler cancels the default only for the gestures
 * it consumes, which also stops the page zoom from firing alongside it.
 */
export function useCtrlZoomKeys({
  targetRef,
  enabled = true,
  onZoomIn,
  onZoomOut,
  onReset,
}: CtrlZoomKeyOptions): void {
  const handlersRef = useRef({ onZoomIn, onZoomOut, onReset });
  useLayoutEffect(() => {
    handlersRef.current = { onZoomIn, onZoomOut, onReset };
  }, [onReset, onZoomIn, onZoomOut]);

  useEffect(() => {
    const target = targetRef.current;
    if (!target || !enabled) return;

    const onKeyDown = (event: KeyboardEvent) => {
      if (
        event.defaultPrevented ||
        event.altKey ||
        (!event.ctrlKey && !event.metaKey)
      ) {
        return;
      }
      const handlers = handlersRef.current;
      if (event.key === "+" || event.key === "=") {
        event.preventDefault();
        handlers.onZoomIn();
      } else if (event.key === "-" || event.key === "_") {
        event.preventDefault();
        handlers.onZoomOut();
      } else if (event.key === "0") {
        event.preventDefault();
        handlers.onReset();
      }
    };

    target.addEventListener("keydown", onKeyDown);
    return () => target.removeEventListener("keydown", onKeyDown);
  }, [enabled, targetRef]);
}

export interface MiddleButtonPanOptions {
  targetRef: RefObject<HTMLElement | null>;
  enabled?: boolean;
  /**
   * Changes whenever `targetRef.current` names a different element (an
   * original view handing over from page images to PDF.js, say). The listeners
   * are bound to that element, so they must move with it.
   */
  bindKey?: unknown;
}

/**
 * Middle-button drag pans the scroll area, a PC alternative to the scrollbars
 * once a zoomed page is wider or taller than the viewport.
 *
 * The listeners are imperative for the same reason the ctrl+wheel ones are:
 * `preventDefault` on a synthetic handler cannot stop the browser's middle-click
 * autoscroll or Linux primary-selection paste. Capture keeps the pan alive when
 * the pointer leaves the column, and the body cursor makes the whole reader say
 * `grabbing` while the drag is live. Nothing is intercepted when the content
 * fits, so a middle click on a short page still behaves like a plain click.
 */
export function useMiddleButtonPan({
  targetRef,
  enabled = true,
  bindKey,
}: MiddleButtonPanOptions): void {
  useEffect(() => {
    const target = targetRef.current;
    if (!target || !enabled) return;

    const scrollable = () =>
      target.scrollWidth > target.clientWidth ||
      target.scrollHeight > target.clientHeight;

    let pan: {
      pointerId: number;
      startX: number;
      startY: number;
      left: number;
      top: number;
    } | null = null;
    let restoreStyles: (() => void) | null = null;

    const restore = () => {
      restoreStyles?.();
      restoreStyles = null;
    };

    // The default actions of these two events are the Linux paste and the
    // link/new-tab open; pointerdown's own cancel does not cover auxclick.
    const blockMiddleClick = (event: MouseEvent) => {
      if (event.button !== 1 || !scrollable()) return;
      event.preventDefault();
    };

    const onPointerDown = (event: PointerEvent) => {
      if (event.button !== 1 || event.pointerType !== "mouse") return;
      if (!scrollable()) return;
      // Kills autoscroll and middle-click paste before the drag starts.
      event.preventDefault();
      pan = {
        pointerId: event.pointerId,
        startX: event.clientX,
        startY: event.clientY,
        left: target.scrollLeft,
        top: target.scrollTop,
      };
      target.setPointerCapture?.(event.pointerId);
      const body = document.body;
      const previousCursor = target.style.cursor;
      const previousScrollBehavior = target.style.scrollBehavior;
      const previousBodyCursor = body.style.cursor;
      const previousUserSelect = body.style.userSelect;
      target.style.cursor = "grabbing";
      // The app opts into smooth scrolling globally; a pan must not animate.
      target.style.scrollBehavior = "auto";
      body.style.cursor = "grabbing";
      body.style.userSelect = "none";
      restoreStyles = () => {
        target.style.cursor = previousCursor;
        target.style.scrollBehavior = previousScrollBehavior;
        body.style.cursor = previousBodyCursor;
        body.style.userSelect = previousUserSelect;
      };
    };

    const onPointerMove = (event: PointerEvent) => {
      if (!pan || event.pointerId !== pan.pointerId) return;
      // The content follows the pointer 1:1: drag right and the view moves left.
      target.scrollLeft = pan.left - (event.clientX - pan.startX);
      target.scrollTop = pan.top - (event.clientY - pan.startY);
    };

    const endPan = (event: PointerEvent) => {
      if (!pan || event.pointerId !== pan.pointerId) return;
      if (target.hasPointerCapture?.(event.pointerId)) {
        target.releasePointerCapture?.(event.pointerId);
      }
      pan = null;
      restore();
    };

    target.addEventListener("pointerdown", onPointerDown);
    target.addEventListener("pointermove", onPointerMove);
    target.addEventListener("pointerup", endPan);
    target.addEventListener("pointercancel", endPan);
    target.addEventListener("lostpointercapture", endPan);
    target.addEventListener("mousedown", blockMiddleClick);
    target.addEventListener("auxclick", blockMiddleClick);
    return () => {
      target.removeEventListener("pointerdown", onPointerDown);
      target.removeEventListener("pointermove", onPointerMove);
      target.removeEventListener("pointerup", endPan);
      target.removeEventListener("pointercancel", endPan);
      target.removeEventListener("lostpointercapture", endPan);
      target.removeEventListener("mousedown", blockMiddleClick);
      target.removeEventListener("auxclick", blockMiddleClick);
      restore();
    };
  }, [bindKey, enabled, targetRef]);
}
