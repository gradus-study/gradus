// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useLayoutEffect, useRef, type RefObject } from "react";

import { onCtrlWheel, panWithMiddleButton } from "@/page-view/gestures";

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
    return onCtrlWheel(target, (direction, event) => onStepRef.current(direction, event));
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

    return panWithMiddleButton(target);
  }, [bindKey, enabled, targetRef]);
}
