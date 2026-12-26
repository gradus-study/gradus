// MIT-licensed project file (not derived from DeepTutor sources).
/** What a student picks out on the pages: words, or a frame around a figure. */
import {
  clamp01, cleanQuote, normaliseRects, placeAt, selectionTextWithoutLineNumbers, type Rect,
} from "./geometry";

export interface Picked {
  page: number;
  /** Null for a frame. */
  text: string | null;
  rects: Rect[];
}

const PAGE = "[data-reader-unit]";
const pageOf = (node: Node | EventTarget | null) =>
  (node instanceof Element ? node : node instanceof Node ? node.parentElement : null)
    ?.closest<HTMLElement>(PAGE) ?? null;
const numberOf = (page: HTMLElement) => Number(page.dataset.readerUnit);

/** The handles of a phone tell of every step; so long they have to rest. */
const REST_MS = 250;

/** Whether the browser's selection lies in the book. */
function rangeIn(box: HTMLElement): Range | null {
  const selection = document.getSelection();
  if (!selection?.rangeCount || selection.isCollapsed) return null;
  const range = selection.getRangeAt(0);
  return box.contains(range.commonAncestorContainer) ? range : null;
}

function wordsIn(box: HTMLElement): Picked | null {
  const range = rangeIn(box);
  // Dragged over the edge of a page, it belongs to the one where it starts.
  const page = range && pageOf(range.startContainer);
  if (!range || !page) return null;
  const text = selectionTextWithoutLineNumbers(range) ?? cleanQuote(document.getSelection()!.toString());
  const rects = normaliseRects([...range.getClientRects()], page.getBoundingClientRect());
  return text && rects.length ? { page: numberOf(page), text, rects } : null;
}

/** Tells of words once the student has finished selecting them, and at once when they are gone. */
export function watchWords(box: HTMLElement, tell: (picked: Picked | null) => void) {
  const listening = new AbortController();
  const { signal } = listening;
  let isDown = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const look = (ms: number) => {
    clearTimeout(timer);
    if (!rangeIn(box)) return tell(null);
    if (!isDown) timer = setTimeout(() => tell(wordsIn(box)), ms);
  };
  document.addEventListener("selectionchange", () => look(REST_MS), { signal });
  box.addEventListener("pointerdown", () => { isDown = true; }, { signal });
  // The finger may leave the book first. A phone takes it away for its own handles.
  for (const kind of ["pointerup", "pointercancel"]) {
    window.addEventListener(kind, () => {
      if (!isDown) return;
      isDown = false;
      if (rangeIn(box)) look(kind === "pointerup" ? 0 : REST_MS);
    }, { signal, capture: true });
  }
  return {
    clear() {
      if (rangeIn(box)) document.getSelection()!.removeAllRanges();
    },
    stop() {
      clearTimeout(timer);
      listening.abort();
    },
  };
}

/** A frame smaller than this was a tap. */
const SMALLEST_PX = 8;
const CORNERS = ["nw", "ne", "sw", "se"] as const;

/** Draws a frame on one page while it is on, and moves the corners of the one that is there. */
export function createFrame(box: HTMLElement, tell: (picked: Picked | null) => void) {
  const listening = new AbortController();
  const { signal } = listening;
  const frame = document.createElement("div");
  frame.className = "page-view-frame";
  for (const corner of CORNERS) {
    const handle = document.createElement("span");
    handle.dataset.corner = corner;
    frame.append(handle);
  }
  let isOn = false;
  let rect: Rect | null = null;
  /** The corner that stays, while another one is moved. */
  let drag: { page: HTMLElement; x: number; y: number } | null = null;

  function clear(): void {
    drag = rect = null;
    frame.remove();
  }
  box.addEventListener("pointerdown", (event) => {
    if (!isOn) return;
    // A second finger: this is going to be a zoom.
    if (!event.isPrimary) {
      if (drag) {
        clear();
        tell(null);
      }
      return;
    }
    const page = pageOf(event.target);
    if (event.button !== 0 || !page) return;
    event.preventDefault();
    const corner = (event.target as HTMLElement).dataset.corner;
    const size = page.getBoundingClientRect();
    drag = corner && rect
      ? { page, x: corner.endsWith("w") ? rect.x1 : rect.x0, y: corner.startsWith("n") ? rect.y1 : rect.y0 }
      : {
        page, x: clamp01((event.clientX - size.left) / size.width),
        y: clamp01((event.clientY - size.top) / size.height),
      };
    box.setPointerCapture?.(event.pointerId);
  }, { signal });
  box.addEventListener("pointermove", (event) => {
    if (!drag || !event.isPrimary) return;
    const size = drag.page.getBoundingClientRect();
    const x = clamp01((event.clientX - size.left) / size.width);
    const y = clamp01((event.clientY - size.top) / size.height);
    rect = {
      x0: Math.min(x, drag.x), y0: Math.min(y, drag.y), x1: Math.max(x, drag.x), y1: Math.max(y, drag.y),
    };
    placeAt(frame, rect);
    drag.page.append(frame);
  }, { signal });
  for (const kind of ["pointerup", "pointercancel"] as const) {
    box.addEventListener(kind, (event) => {
      if (!drag || !event.isPrimary) return;
      const { width, height } = drag.page.getBoundingClientRect();
      const page = numberOf(drag.page);
      drag = null;
      const isFrame = rect && (rect.x1 - rect.x0) * width >= SMALLEST_PX && (rect.y1 - rect.y0) * height >= SMALLEST_PX;
      if (!isFrame) clear();
      tell(rect && { page, text: null, rects: [rect] });
    }, { signal });
  }
  return {
    turn(on: boolean) {
      isOn = on;
      box.classList.toggle("page-view-framing", on);
    },
    clear,
    stop: () => listening.abort(),
  };
}
