// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/reading/PdfDocumentView.tsx.
/**
 * Shows a PDF in an element of any interface: scrolling, zooming, selecting words and framing
 * figures. It only draws and tells what the student does. Buttons, words, colours and what becomes
 * of a selection belong to the interface; the variables for the looks are in `page-view.css`, which
 * the interface has to load.
 */
import { createStore, type Readable } from "../core/store";
import { onScreen, placeAt, type Rect } from "./geometry";
import { onCtrlWheel, onPinch, panWithMiddleButton, type Point } from "./gestures";
import { openFile, type PdfFile } from "./pdf-file";
import { createPage, type Drawing, type PdfPage } from "./pdf-page";
import { loadPdfjs, pdfjsCMapUrl, pdfjsWasmUrl, type PdfDocument } from "./pdfjs";
import { createFrame, watchWords, type Picked } from "./select";

export type { Rect };

export interface PdfState {
  /** `failed`: the file cannot be opened, or the server does not give it any more. */
  is: "loading" | "ready" | "failed";
  /** The page being read: the one that fills most of the view, or the one last asked for. */
  page: number;
  pageCount: number | null;
  /** 1 is as wide as the box. */
  zoom: number;
  /** How far this page is. `failed` may still become `drawn`, when what was missing arrives. */
  pageIs: Drawing;
  /** Of this page; false for a scan. Null while nobody knows it. */
  canSelectText: boolean | null;
  isSelectingArea: boolean;
}

export interface Selection extends Picked {
  /** Where it is on the screen now, for a button beside it. */
  on: DOMRect;
}

export interface PdfOptions {
  url: string;
  /** The address sends a list of the pages with the file (`hasOpeningIndex` in `core/reading`). */
  hasOpeningIndex?: boolean;
  page: number;
  zoom?: number;
  /** The widest a page gets at zoom 1, in CSS pixels. */
  maxPageWidth?: number;
  /** Shown until the page itself is drawn. Asked for when the page comes near. */
  pageImage?(page: number): string | null | Promise<string | null>;
  /** Stands on a page that cannot be drawn and has no image. */
  failedText?: string;
  /** False: the interface itself zooms and pans with wheel, fingers and mouse. */
  hasGestures?: boolean;
}

export interface PdfView {
  state: Readable<PdfState>;
  /** What is selected, once the student has finished; null when nothing is. */
  selection: Readable<Selection | null>;
  /** Pages count from one. `rects` are marked until the next jump. */
  goTo(page: number, rects?: Rect[]): void;
  zoomTo(zoom: number): void;
  /** Turn framing on or off. While it is on, a finger draws a frame and does not scroll; it stays on,
   *  so that a frame can be corrected. Turning it off drops the frame. */
  selectArea(on: boolean): void;
  clearSelection(): void;
  /** After `failed`, of the file or of the page: fetch and draw again what is missing. */
  retry(): void;
  destroy(): void;
}

/** Between two pages; `page-view.css` uses it too. */
export const PDF_PAGE_GAP = 16;
/** Pages drawn on each side of the one being read. */
const DRAWN_AROUND = 1;
/** Pages this close keep what pdf.js has read of them: coming back only draws them again. */
const KEPT_AROUND = 6;
const NARROWEST_PAGE = 240;
const [SMALLEST_ZOOM, LARGEST_ZOOM, ZOOM_STEP] = [0.5, 3, 0.25];
/** Height by width of A4, until the first page is read. */
const A4 = 1.414;

/**
 * Measured on a 20 Mbps link with a large scan: opening reads every page dictionary, and with
 * pdf.js's 64 KB the first page came after 11–12 s, with 8 KB after 5–6 s. For the same reason
 * nothing is fetched ahead.
 */
const PART_SIZE = 8 * 1024;
/**
 * With an opening index only a few places of the file are read, one after the other. Larger parts
 * then save waiting; without the index they would bring most of the file.
 */
const PART_SIZE_WITH_INDEX = 64 * 1024;

const MAX_REPLACED = 3;

/** `box` is the element that scrolls. What is in it, and its padding, belong to this until
 *  `destroy`; its size, role and label belong to the interface. This also adds and removes classes
 *  of `box`: an interface that sets `class` anew while it is shown would wipe them. */
export function showPdf(box: HTMLElement, options: PdfOptions): PdfView {
  const clampZoom = (zoom: number) => Math.min(LARGEST_ZOOM, Math.max(SMALLEST_ZOOM, zoom));
  const state = createStore<PdfState>({
    is: "loading", page: Math.max(1, options.page), pageCount: null, zoom: clampZoom(options.zoom ?? 1),
    pageIs: "drawing", canSelectText: null, isSelectingArea: false,
  });
  const selection = createStore<Selection | null>(null);
  const column = document.createElement("div");
  column.className = "page-view-column";
  box.classList.add("page-view");
  box.replaceChildren(column);

  let doc: PdfDocument | null = null;
  let file: PdfFile | null = null;
  /** The pages in order. Before the file is there, only the one that was asked for. */
  let pages: PdfPage[] = [];
  let ratio = A4;
  let fitted = 0;
  let { zoom } = state.get();
  let isDestroyed = false;
  const partSize = options.hasOpeningIndex ? PART_SIZE_WITH_INDEX : PART_SIZE;
  let failedOffline = false;
  let replaced = 0;
  let isPinching = false;
  let zoomAtStart = 1;
  const drawn = new Set<PdfPage>();
  const kept = new Set<PdfPage>();
  let marks: HTMLElement[] = [];
  let wantedRects: Rect[] = [];
  let picked: Picked | null = null;
  /** The last jump, and where it ended. The page at the end may fill less of the view than others. */
  let landed: { page: number; top: number } | null = null;

  const pageAt = (number: number): PdfPage | undefined => doc ? pages[number - 1] : pages[0];
  function change(to: Partial<PdfState> = {}): void {
    if (isDestroyed) return;
    const before = state.get();
    const page = pageAt(to.page ?? before.page);
    const next = {
      ...before, ...to, pageIs: page?.drawing ?? "drawing", canSelectText: page?.hasText ?? null,
    };
    const keys = Object.keys(next) as (keyof PdfState)[];
    if (keys.some((key) => next[key] !== before[key])) state.set(next);
  }

  // -- size and place --------------------------------------------------------

  function fit(): number {
    const { paddingLeft, paddingRight } = getComputedStyle(box);
    const room = box.clientWidth - (parseFloat(paddingLeft) || 0) - (parseFloat(paddingRight) || 0);
    return Math.max(NARROWEST_PAGE, Math.min(options.maxPageWidth ?? Infinity, room));
  }
  function resizePages(): void {
    const width = Math.max(1, Math.round(fitted * zoom));
    for (const page of pages) page.resize(width, ratio);
  }
  /** Change sizes so that what is at `from` on the screen is at `to` afterwards. */
  function keepPlace(resize: () => void, from?: Point, to = from): void {
    const view = box.getBoundingClientRect();
    const at = from ?? { x: view.left + box.clientWidth / 2, y: view.top };
    const goal = to ?? at;
    const page = pages.find(({ element }) => {
      const { height, bottom } = element.getBoundingClientRect();
      return height > 0 && bottom > at.y;
    });
    const before = page?.element.getBoundingClientRect();
    resize();
    if (!page || !before) return;
    const after = page.element.getBoundingClientRect();
    // Above the page there is only the gap, which has always the same size.
    const inside = Math.max(0, at.y - before.top) / before.height;
    const above = Math.max(0, before.top - at.y);
    box.scrollTop = Math.max(0, box.scrollTop + after.top - above + inside * after.height - goal.y);
    box.scrollLeft += after.left + (at.x - before.left) / before.width * after.width - goal.x;
  }
  function zoomTo(next: number, from?: Point, to?: Point): void {
    if (!Number.isFinite(next) || isDestroyed || clampZoom(next) === zoom) return;
    zoom = clampZoom(next);
    keepPlace(resizePages, from, to);
    change({ zoom });
    moved();
  }
  function refit(): void {
    const width = fit();
    if (width === fitted) return;
    fitted = width;
    keepPlace(resizePages);
    moved();
    redraw();
  }

  // -- which pages are drawn -------------------------------------------------

  /** Only a few pages have a picture: those of a whole book would not fit into memory. */
  function drawNear(): void {
    const { page: middle } = state.get();
    const near = (around: number) => new Set(doc
      ? pages.slice(Math.max(0, middle - 1 - around), middle + around) : pages);
    const [toDraw, toKeep] = [near(DRAWN_AROUND), near(KEPT_AROUND)];
    for (const page of drawn) {
      if (toDraw.has(page)) continue;
      drawn.delete(page);
      page.clear();
    }
    for (const page of kept) {
      if (toKeep.has(page)) continue;
      kept.delete(page);
      page.forget();
    }
    for (const page of toDraw) {
      if (drawn.has(page)) continue;
      drawn.add(page);
      kept.add(page);
      draw(page);
    }
  }
  function draw(page: PdfPage): void {
    page.draw(doc);
    // It may need a part that was given up before, and pdf.js will not ask for that again.
    file?.again();
  }
  function redraw(): void {
    if (!isPinching) for (const page of drawn) draw(page);
  }

  // -- the page being read ---------------------------------------------------

  /** Measured, not observed: an `IntersectionObserver` never fires in some embedded browsers. */
  function mostInView(): number | null {
    const view = box.getBoundingClientRect();
    let best = { page: 0, covered: 0 };
    pages.forEach(({ element }, index) => {
      const { top, bottom } = element.getBoundingClientRect();
      const covered = Math.min(bottom, view.bottom) - Math.max(top, view.top);
      if (covered > best.covered) best = { page: index + 1, covered };
    });
    return best.page || null;
  }
  /** The pages have scrolled or changed their size. */
  function moved(): void {
    if (!doc) return;
    if (landed && Math.abs(box.scrollTop - landed.top) > 1) landed = null;
    change({ page: landed?.page ?? mostInView() ?? state.get().page });
    drawNear();
    showSelection();
  }
  let frame = 0;
  const onScroll = () => {
    frame ||= requestAnimationFrame(() => {
      frame = 0;
      moved();
    });
  };

  function goTo(number: number, rects: Rect[] = []): void {
    if (isDestroyed) return;
    const page = Math.min(Math.max(1, Math.floor(number) || 1), doc ? pages.length : Infinity);
    for (const mark of marks.splice(0)) mark.remove();
    if (!doc) {
      wantedRects = rects;
      if (page !== state.get().page) stand(page);
      return;
    }
    const { element } = pages[page - 1];
    marks = rects.map((rect) => {
      const mark = document.createElement("span");
      mark.className = "page-view-mark";
      placeAt(mark, rect);
      element.append(mark);
      return mark;
    });
    const size = element.getBoundingClientRect();
    const first = Math.min(...rects.map(({ y0 }) => y0)) * size.height;
    // A place further down is shown with some of what comes before it.
    const down = rects.length ? Math.max(0, first - box.clientHeight / 3) : 0;
    const top = box.scrollTop + size.top - box.getBoundingClientRect().top - PDF_PAGE_GAP + down;
    // Set, never animated: a smooth jump does nothing at all in some embedded browsers.
    box.scrollTop = Math.max(0, top);
    landed = { page, top: box.scrollTop };
    moved();
  }

  // -- the file --------------------------------------------------------------

  function addPage(number: number): PdfPage {
    return createPage(number, {
      image: () => options.pageImage?.(number) ?? null,
      failedText: options.failedText,
      onChange: () => change(),
      onShape(resize) {
        const isLanded = landed && Math.abs(box.scrollTop - landed.top) <= 1;
        keepPlace(resize);
        if (landed && isLanded) landed.top = box.scrollTop;
        onScroll();
      },
    });
  }
  function setPages(next: PdfPage[]): void {
    for (const page of drawn) page.clear();
    drawn.clear();
    kept.clear();
    pages = next;
    resizePages();
    column.replaceChildren(...pages.map(({ element }) => element));
  }
  /** The image of one page stands for the whole file until that is there. */
  function stand(page: number): void {
    setPages(options.pageImage ? [addPage(page)] : []);
    change({ page });
    drawNear();
  }

  /** Ends the fetching, and gives back the worker with its copy of the file. */
  let closeFile = () => {};
  function giveUpFile(error: unknown): void {
    closeFile();
    failedOffline = !navigator.onLine;
    // An interface may go on with the images of the pages; only this says why.
    console.warn("[pdf] The document could not be opened", error);
    if (doc) for (const page of drawn) page.stuck();
    change({ is: "failed" });
  }
  function replaceFile(error: Error): void {
    if (isDestroyed) return;
    // While somebody is still writing the file, it would be another one each time.
    if ((replaced += 1) > MAX_REPLACED) return giveUpFile(error);
    // It lies on the old file.
    clearSelection();
    closeFile();
    doc = null;
    file = null;
    stand(state.get().page);
    console.warn("[pdf] The document changed while it was opening", error);
    change({ is: "loading", pageCount: null });
    void open();
  }
  async function open(): Promise<void> {
    const closing = new AbortController();
    const { signal } = closing;
    closeFile = () => closing.abort();
    try {
      const pdfjs = await loadPdfjs();
      if (signal.aborted) return;
      const fetched = await openFile(pdfjs, options.url, {
        partSize,
        signal,
        onStuck() {
          if (state.get().is !== "ready") giveUpFile(new Error("A part of the file did not come"));
          else for (const page of drawn) page.stuck();
        },
        onRefused: giveUpFile,
        onChanged: replaceFile,
      });
      if (signal.aborted) return;
      const task = pdfjs.getDocument({
        ...fetched.source,
        // For JPEG2000 and JBIG2, which scans use.
        wasmUrl: pdfjsWasmUrl(),
        // Without these most Chinese PDFs lose words, in the picture and in the text.
        cMapUrl: pdfjsCMapUrl(),
        cMapPacked: true,
        disableAutoFetch: true,
        disableStream: true,
        rangeChunkSize: partSize,
      });
      // The task, not the document, gives back the worker.
      signal.addEventListener("abort", () => void task.destroy());
      const opened = await task.promise;
      const { width, height } = (await opened.getPage(1)).getViewport({ scale: 1 });
      if (signal.aborted) return;
      if (width > 0) ratio = height / width;
      [doc, file] = [opened, fetched];
      setPages(Array.from({ length: opened.numPages }, (_, index) => addPage(index + 1)));
      change({ is: "ready", pageCount: opened.numPages, page: Math.min(state.get().page, opened.numPages) });
      goTo(state.get().page, wantedRects);
      wantedRects = [];
    } catch (error) {
      if (signal.aborted) return;
      giveUpFile(error);
    }
  }
  function retry(): void {
    const { is } = state.get();
    if (is === "failed") {
      // It lies on a page that will be replaced.
      clearSelection();
      replaced = 0;
      change({ is: "loading" });
      void open();
    }
    if (is !== "ready") return;
    file?.again();
    for (const page of drawn) if (page.drawing === "failed") draw(page);
  }
  const onOnline = () => {
    // An interface that left for the images of the pages has closed this part by now.
    if (file?.isMissing() || (failedOffline && state.get().is === "failed")) retry();
  };

  // -- what the student does -------------------------------------------------

  function showSelection(): void {
    if (isDestroyed || !picked && !selection.get()) return;
    const page = picked && pageAt(picked.page);
    selection.set(picked && page
      ? { ...picked, on: onScreen(picked.rects, page.element.getBoundingClientRect()) } : null);
  }
  function pick(next: Picked | null): void {
    picked = next;
    showSelection();
  }
  const words = watchWords(box, (found) => {
    if (!state.get().isSelectingArea) pick(found);
  });
  const area = createFrame(box, pick);
  function clearSelection(): void {
    words.clear();
    area.clear();
    pick(null);
  }

  if (options.hasGestures !== false) box.classList.add("page-view-zooms");
  const gestures = options.hasGestures === false ? [] : [
    onCtrlWheel(box, (direction, { clientX: x, clientY: y }) => {
      zoomTo(zoom + direction * ZOOM_STEP, { x, y });
      redraw();
    }),
    panWithMiddleButton(box),
    onPinch(box, {
      start() { [isPinching, zoomAtStart] = [true, zoom]; },
      move: (factor, from, to) => zoomTo(zoomAtStart * factor, from, to),
      end() {
        isPinching = false;
        redraw();
      },
    }),
  ];

  box.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("online", onOnline);
  const observer = new ResizeObserver(refit);
  fitted = fit();
  stand(state.get().page);
  observer.observe(box);
  void open();

  return {
    state,
    selection,
    goTo,
    zoomTo(next) {
      zoomTo(next);
      redraw();
    },
    selectArea(on) {
      if (isDestroyed || on === state.get().isSelectingArea) return;
      clearSelection();
      area.turn(on);
      change({ isSelectingArea: on });
    },
    clearSelection,
    retry,
    destroy() {
      if (isDestroyed) return;
      isDestroyed = true;
      cancelAnimationFrame(frame);
      observer.disconnect();
      box.removeEventListener("scroll", onScroll);
      window.removeEventListener("online", onOnline);
      for (const stop of [...gestures, words.stop, area.stop]) stop();
      for (const page of drawn) page.clear();
      for (const page of kept) page.forget();
      closeFile();
      box.classList.remove("page-view", "page-view-zooms", "page-view-framing");
      box.replaceChildren();
    },
  };
}
