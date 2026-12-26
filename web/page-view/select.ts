// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/reading/PdfDocumentView.tsx.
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
  let framed: { page: HTMLElement; rect: Rect } | null = null;
  /** `x` and `y` are where it began, or the corner that stays while another one is moved. */
  let drag: { page: HTMLElement; x: number; y: number; rect: Rect | null } | null = null;

  function show(page: HTMLElement, rect: Rect): void {
    placeAt(frame, rect);
    if (frame.parentNode !== page) page.append(frame);
  }
  /** Give up the drag; what was framed before is there again. */
  function giveUp(): void {
    drag = null;
    if (framed) show(framed.page, framed.rect);
    else frame.remove();
  }
  box.addEventListener("pointerdown", (event) => {
    if (!isOn) return;
    // A second finger: this is going to be a zoom.
    if (!event.isPrimary) return giveUp();
    const page = pageOf(event.target);
    if (event.button !== 0 || !page) return;
    event.preventDefault();
    const corner = (event.target as HTMLElement).dataset.corner;
    const size = page.getBoundingClientRect();
    if (corner && framed) {
      const { x0, y0, x1, y1 } = framed.rect;
      drag = { page, rect: null, x: corner.endsWith("w") ? x1 : x0, y: corner.startsWith("n") ? y1 : y0 };
    } else {
      drag = {
        page, rect: null, x: clamp01((event.clientX - size.left) / size.width),
        y: clamp01((event.clientY - size.top) / size.height),
      };
    }
    box.setPointerCapture?.(event.pointerId);
  }, { signal });
  box.addEventListener("pointermove", (event) => {
    if (!drag || !event.isPrimary) return;
    const size = drag.page.getBoundingClientRect();
    const x = clamp01((event.clientX - size.left) / size.width);
    const y = clamp01((event.clientY - size.top) / size.height);
    drag.rect = {
      x0: Math.min(x, drag.x), y0: Math.min(y, drag.y), x1: Math.max(x, drag.x), y1: Math.max(y, drag.y),
    };
    show(drag.page, drag.rect);
  }, { signal });
  box.addEventListener("pointerup", (event) => {
    if (!drag || !event.isPrimary) return;
    const { page, rect } = drag;
    const { width, height } = page.getBoundingClientRect();
    if (!rect || (rect.x1 - rect.x0) * width < SMALLEST_PX || (rect.y1 - rect.y0) * height < SMALLEST_PX) {
      return giveUp();
    }
    drag = null;
    framed = { page, rect };
    tell({ page: numberOf(page), text: null, rects: [rect] });
  }, { signal });
  box.addEventListener("pointercancel", (event) => {
    if (drag && event.isPrimary) giveUp();
  }, { signal });
  return {
    turn(on: boolean) {
      isOn = on;
      box.classList.toggle("page-view-framing", on);
    },
    clear() {
      framed = null;
      giveUp();
    },
    stop: () => listening.abort(),
  };
}
