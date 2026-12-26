// MIT-licensed project file (not derived from DeepTutor sources).
/** What fingers, wheel and mouse do to a page, apart from selecting. Each function starts listening
 *  and answers with the way to stop. */

/**
 * How much wheel travel adds up to one zoom step.
 *
 * A mouse wheel notch reports ~100px in one event and must move exactly one
 * step. A trackpad pinch reports a stream of small deltas whose direction
 * flips with the fingers; accumulating them means a pinch walks through the
 * steps instead of jumping to the end of the range.
 */
const WHEEL_STEP_THRESHOLD = 50;

/**
 * Turns ctrl/meta + wheel inside `target` into zoom steps: +1 is in, -1 is out.
 *
 * The gesture is consumed in full, so neither the browser zooms nor the page
 * scrolls. A plain wheel is left alone. Trackpad pinch arrives as ctrl+wheel.
 */
export function onCtrlWheel(
  target: HTMLElement,
  onStep: (direction: -1 | 1, event: WheelEvent) => void,
): () => void {
  let accumulated = 0;
  const onWheel = (event: WheelEvent) => {
    // On macOS the pinch gesture can also report the Meta key.
    if (!event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    if (event.deltaY === 0) return;
    // A line- or page-mode wheel only comes from a discrete mouse notch
    // (Firefox reports lines), so one event is exactly one step.
    if (event.deltaMode !== 0) {
      accumulated = 0;
      onStep(event.deltaY < 0 ? 1 : -1, event);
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
    onStep(delta < 0 ? 1 : -1, event);
  };
  // Not passive: only then can the zoom of the browser be stopped.
  target.addEventListener("wheel", onWheel, { passive: false });
  return () => target.removeEventListener("wheel", onWheel);
}

/**
 * Middle-button drag pans the scroll area, a PC alternative to the scrollbars
 * once a zoomed page is wider or taller than the viewport.
 *
 * Capture keeps the pan alive when the pointer leaves the column, and the body
 * cursor says `grabbing` while the drag is live. Nothing is intercepted when
 * the content fits, so a middle click on a short page stays a plain click.
 */
export function panWithMiddleButton(target: HTMLElement): () => void {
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
}

export interface Point { x: number; y: number }

/** Two fingers: how much further apart they are than at the start, and where the point between them
 *  was and is. One finger scrolls as ever. */
export function onPinch(target: HTMLElement, tell: {
  start(): void;
  move(factor: number, from: Point, to: Point): void;
  end(): void;
}): () => void {
  let first = 0;
  let middle: Point = { x: 0, y: 0 };
  const fingers = ({ touches: [a, b] }: TouchEvent) => ({
    apart: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY),
    middle: { x: (a.clientX + b.clientX) / 2, y: (a.clientY + b.clientY) / 2 },
  });
  const onTouch = (event: TouchEvent) => {
    if (event.touches.length === 2) {
      if (!first) tell.start();
      ({ apart: first, middle } = fingers(event));
    } else if (first) {
      first = 0;
      tell.end();
    }
  };
  const onMove = (event: TouchEvent) => {
    if (!first || event.touches.length !== 2) return;
    event.preventDefault();
    const now = fingers(event);
    tell.move(now.apart / first, middle, now.middle);
    middle = now.middle;
  };
  /** A finger goes on telling the element where it came down. New words may have replaced that
   *  meanwhile, and then `target` hears no more of it. */
  const onLost = (event: TouchEvent) => {
    if (target.contains(event.currentTarget as Node)) return;
    if (event.type === "touchmove") onMove(event);
    else onTouch(event);
  };
  let held: EventTarget[] = [];
  const letGo = () => {
    for (const element of held.splice(0)) {
      for (const kind of ["touchmove", "touchend", "touchcancel"]) {
        element.removeEventListener(kind, onLost as EventListener);
      }
    }
  };
  const onDown = (event: TouchEvent) => {
    if (event.touches.length === 1) letGo();
    const element = event.target;
    if (!element || held.includes(element)) return;
    held.push(element);
    for (const kind of ["touchmove", "touchend", "touchcancel"]) {
      element.addEventListener(kind, onLost as EventListener, { passive: false });
    }
  };
  target.addEventListener("touchstart", onDown, { passive: true });
  const kinds = ["touchstart", "touchend", "touchcancel"] as const;
  for (const kind of kinds) target.addEventListener(kind, onTouch, { passive: true });
  target.addEventListener("touchmove", onMove, { passive: false });
  return () => {
    for (const kind of kinds) target.removeEventListener(kind, onTouch);
    target.removeEventListener("touchmove", onMove);
    target.removeEventListener("touchstart", onDown);
    letGo();
  };
}
