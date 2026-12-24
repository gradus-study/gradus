"use client";
// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/reading/PdfDocumentView.tsx.

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type RefObject,
} from "react";
import { Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  loadPdfjs,
  pdfjsCMapUrl,
  pdfjsWasmUrl,
  type PdfDocument,
} from "@/lib/pdfjs-loader";
import { domRangeForQuote } from "./quote-locator";
import {
  cleanQuote,
  selectionTextWithoutLineNumbers,
  locatorOfSelection,
  normaliseRects,
} from "./selection";
import {
  type PdfAnnotationItem as AnnotationItem,
  type NormalisedRect,
  type ReadingTextSelector,
} from "./pdf-types";
import { PdfPage } from "./PdfPage";

/** Pages kept rendered on each side of the viewport. */
const RENDER_MARGIN = 1;
/** Pages this close keep their parsed form after their canvas is freed. */
const RETAIN_MARGIN = 6;
/** How long a `reader_goto` highlight pulses before fading. */
export const PDF_PAGE_GAP = 16;

/**
 * Byte-range size the KB reader asks pdf.js to use.
 *
 * Measured on a local 20 Mbps link with a large scanned PDF:
 * opening the document reads every page dictionary, and at the default 64 KB
 * range page 1 appeared after 11–12 s. At 8 KB it appeared after 5–6 s, close
 * to the existing page-image render (~1 s). This pairs with auto-fetch and
 * streaming off so opening does not pull the whole book first.
 */
export const READER_PDF_RANGE_CHUNK_SIZE = 8 * 1024;

export interface SelectionPayload {
  locator: number;
  quote: string;
  /**
   * The quote as reading text, when the page put something that is not text
   * into it (margin line numbers). Questions carry this; marks keep `quote`.
   */
  text?: string;
  rects: NormalisedRect[];
  sourceAnchor?: string;
  selectors?: ReadingTextSelector[];
  /** Viewport coordinates of the selection, for popover placement. */
  anchor: { x: number; y: number };
}

export interface JumpRequest {
  locator: number;
  quote?: string;
  /** Changes on every request so repeats of the same target still fire. */
  nonce: number;
}

export interface PdfDocumentViewProps {
  /**
   * Direct PDF URL. The KB reader passes the raw-file route so pdf.js can ask
   * for HTTP ranges instead of loading one document through the reading API.
   */
  url?: string;
  unitCount: number;
  annotations: AnnotationItem[];
  jump: JumpRequest | null;
  highlightedAnnotationId?: string | null;
  onSelection: (payload: SelectionPayload | null) => void;
  onAnnotationClick?: (annotation: AnnotationItem) => void;
  onVisibleLocatorChange?: (locator: number) => void;
  /**
   * The document's real page count, reported once it has opened.
   *
   * `unitCount` comes from the host's catalogue, which may be missing (the page
   * list stops at one) or stale (it names pages this PDF does not have).
   * PDF.js always knows the truth, so the view renders and clamps jumps against
   * `numPages`; a host with a shorter page list can use this to fill it in.
   */
  onPageCountChange?: (count: number) => void;
  /**
   * Ask pdf.js not to fetch ahead of the pages it is showing. The raw-file
   * route answers Range requests, so the reader lets pdf.js pull one chunk at
   * a time instead of warming the whole book.
   */
  disableAutoFetch?: boolean;
  /** Keep the whole file out of memory; pair with `disableAutoFetch`. */
  disableStream?: boolean;
  /**
   * Byte-range chunk size. `null` keeps pdf.js's own default (64 KB); omitted
   * keeps this view's 1 MB default for the reading-material route.
   */
  rangeChunkSize?: number | null;
  /** The document could not be opened; a caller may fall back to page images. */
  onLoadError?: () => void;
  /**
   * The requested page has been scrolled into view (or the attempt gave up).
   * A host that suppresses visible-locator reports until a deep link lands can
   * resume following the PDF here.
   */
  onJumpHandled?: (locator: number, landed: boolean) => void;
  /**
   * Release the jump target's render slot once the jump has landed. The KB
   * reader turns this on so a citation page left behind by scrolling does not
   * stay rendered for the rest of the session.
   */
  releaseJump?: boolean;
  /**
   * Receives this view's scroll element, so a host reader can attach its own
   * header and gesture behaviour to the PDF column.
   */
  scrollContainerRef?: RefObject<HTMLDivElement | null>;
  /**
   * Landmark and keyboard semantics for the scroll surface.
   *
   * A host that hands its own reading column over to this view (the reader's
   * original mode) has to carry the column's `role`, `tabIndex` and label
   * across, or the scroll region stops being reachable with the keyboard and
   * arrows/PageDown no longer scroll the document.
   */
  scrollRole?: string;
  scrollTabIndex?: number;
  scrollAriaLabel?: string;
  /**
   * A page's canvas rendered and painted. A host that keeps a faster view on
   * top until the PDF is ready uses this to make a flash-free handoff.
   */
  onPagePainted?: (locator: number) => void;
  /** A page that PDF.js cannot draw, so `onPagePainted` will not follow. */
  onPagePaintFailed?: (locator: number) => void;
  /** Extra classes for the scroll surface (host-specific insets, say). */
  className?: string;
  /** Widest fitted page to draw. Defaults to the workspace's 1100 px. */
  maxPageWidth?: number;
  /**
   * Page zoom as a percentage of the fitted width (`100` = fit width).
   *
   * The reader's original view keeps one zoom state across the page-image and
   * PDF.js renderers, so the handoff must not change the page's size. This is
   * applied to the width handed to `PdfPage`; the canvas viewport follows that
   * width, which re-renders the bitmap at the new scale instead of stretching
   * an old one with CSS.
   */
  zoom?: number;
  /**
   * Horizontal breathing room inside the scroll surface. The page width
   * measurement subtracts it, so a host that removes the padding must say so
   * here or the page shrinks twice.
   */
  horizontalPadding?: number;
}

/**
 * Scrolling PDF view with windowed rendering.
 *
 * Every page is laid out at its real height from the start (measured from page
 * one and refined as pages render), so the scrollbar is honest and jumping to a
 * locator lands in the right place without rendering the pages in between. Only
 * pages near the viewport hold a canvas — a 600-page book would otherwise
 * exhaust canvas memory long before the user reached the end.
 */
export function PdfDocumentView({
  url,
  unitCount,
  annotations,
  jump,
  highlightedAnnotationId,
  onSelection,
  onAnnotationClick,
  onVisibleLocatorChange,
  onPageCountChange,
  disableAutoFetch = false,
  disableStream = false,
  rangeChunkSize,
  onLoadError,
  onJumpHandled,
  releaseJump = false,
  scrollContainerRef,
  scrollRole,
  scrollTabIndex,
  scrollAriaLabel,
  onPagePainted,
  onPagePaintFailed,
  className,
  maxPageWidth = 1100,
  zoom = 100,
  horizontalPadding = 24,
}: PdfDocumentViewProps) {
  const { t } = useTranslation();
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const documentUrl = url ?? "";
  // Loaded document and load error are both tagged with the material they
  // belong to, so switching documents invalidates them by derivation instead of
  // by a synchronous reset inside the effect (which would cascade a render).
  const [loaded, setLoaded] = useState<{
    documentUrl: string;
    doc: PdfDocument;
    ratio: number;
  } | null>(null);
  const [loadError, setLoadError] = useState<{
    documentUrl: string;
    message: string;
  } | null>(null);
  const [pageWidth, setPageWidth] = useState(0);
  const committedWidthRef = useRef(0);
  const resizeAnchorRef = useRef<{
    doc: PdfDocument;
    locator: string;
    fraction: number;
    viewportOffset: number;
  } | null>(null);
  const [visibleLocator, setVisibleLocator] = useState(1);
  // Tagged with the jump's nonce for the same reason: a stale flash cannot
  // outlive the request that produced it.
  const [flash, setFlash] = useState<{
    nonce: number;
    locator: number;
    rects: NormalisedRect[];
  } | null>(null);
  // A jump stops widening the render window once it has landed. Keeping it
  // "pending" forever would pin a page far from the viewport in memory.
  const [settledJumpNonce, setSettledJumpNonce] = useState(0);
  // The error callback is read through a ref so a host that rebuilds its
  // closure does not make this effect reopen the document.
  const onLoadErrorRef = useRef(onLoadError);
  useLayoutEffect(() => {
    onLoadErrorRef.current = onLoadError;
  }, [onLoadError]);
  const onJumpHandledRef = useRef(onJumpHandled);
  useLayoutEffect(() => {
    onJumpHandledRef.current = onJumpHandled;
  }, [onJumpHandled]);
  const onPagePaintedRef = useRef(onPagePainted);
  useLayoutEffect(() => {
    onPagePaintedRef.current = onPagePainted;
  }, [onPagePainted]);
  const onPageCountChangeRef = useRef(onPageCountChange);
  useLayoutEffect(() => {
    onPageCountChangeRef.current = onPageCountChange;
  }, [onPageCountChange]);
  // Locators whose canvas has painted. A jump to a page that was already
  // rendered must re-announce it: the host may not have been listening when
  // the first report arrived (its catalogue was still loading, say).
  const paintedLocatorsRef = useRef(new Set<number>());
  const handlePagePainted = useCallback((locator: number) => {
    paintedLocatorsRef.current.add(locator);
    onPagePaintedRef.current?.(locator);
  }, []);
  // The record follows the canvas, not the page: `PdfPage` frees the bitmap
  // once it leaves the render window, so a jump back to it must wait for a
  // fresh paint instead of re-announcing an empty canvas.
  const handlePageUnpainted = useCallback((locator: number) => {
    paintedLocatorsRef.current.delete(locator);
  }, []);

  const doc = loaded?.documentUrl === documentUrl ? loaded.doc : null;
  const fallbackRatio =
    loaded?.documentUrl === documentUrl ? loaded.ratio : 1.414; // A4 until measured
  // `pageWidth` is the fitted width; zoom multiplies it without changing the
  // measurement that a container resize anchors to. Whole pixels keep the
  // canvas viewport and the page box at the same size.
  const zoomScale = Number.isFinite(zoom) && zoom > 0 ? zoom / 100 : 1;
  const renderedWidth = Math.max(1, Math.round(pageWidth * zoomScale));
  // The opened document is authoritative: a catalogue can omit `page_count`
  // (the host then lists one page) or overstate it (a jump would be clamped to
  // a page this PDF does not have). Fall back to the host's count only until
  // PDF.js has answered.
  const unitTotal =
    doc && Number.isFinite(doc.numPages) && doc.numPages > 0
      ? Math.floor(doc.numPages)
      : unitCount;
  const error =
    loadError?.documentUrl === documentUrl ? loadError.message : null;
  const pendingJump =
    jump && jump.nonce !== settledJumpNonce ? jump : null;

  const attachScrollElement = useCallback(
    (node: HTMLDivElement | null) => {
      scrollRef.current = node;
      if (scrollContainerRef) scrollContainerRef.current = node;
    },
    [scrollContainerRef],
  );

  // -- document ------------------------------------------------------------

  useEffect(() => {
    let cancelled = false;
    // The loading task — not the document proxy — owns `destroy()`, and
    // destroying it is what releases the worker port and the buffered file.
    let task: { destroy: () => Promise<void> } | null = null;

    (async () => {
      try {
        if (!documentUrl) throw new Error("No PDF document URL");
        const pdfjs = await loadPdfjs();
        const loadingTask = pdfjs.getDocument({
          url: documentUrl,
          // PDF.js loads OpenJPEG/JBIG2/QCMS from these assets when a PDF uses
          // JPEG2000 or other formats that are not decoded in pure JS.
          wasmUrl: pdfjsWasmUrl(),
          // CID fonts (most CJK documents) are translated through PDF.js'
          // predefined character maps; without this the font is dropped and its
          // runs vanish from both the canvas and the text layer.
          cMapUrl: pdfjsCMapUrl(),
          cMapPacked: true,
          // The raw route sits behind the session cookie like every other API
          // route; pdf.js does its own fetching, so it needs telling.
          withCredentials: true,
          disableAutoFetch,
          disableStream,
          // pdf.js asks for the file in 64 KB ranges by default. Behind the
          // app's proxy each range is a full request, and a browser runs six
          // at a time, so a few-MB paper queued dozens of them before its
          // pages could draw. 1 MB ranges ask for the same bytes in a handful.
          // `null` keeps pdf.js's default for routes that stream by range.
          ...(rangeChunkSize === null
            ? {}
            : { rangeChunkSize: rangeChunkSize ?? 1 << 20 }),
        });
        task = loadingTask;
        const opened: PdfDocument = await loadingTask.promise;
        if (cancelled) return;
        const first = await opened.getPage(1);
        const viewport = first.getViewport({ scale: 1 });
        if (cancelled) return;
        setLoaded({
          documentUrl,
          doc: opened,
          ratio: viewport.width > 0 ? viewport.height / viewport.width : 1.414,
        });
        if (Number.isFinite(opened.numPages) && opened.numPages > 0) {
          onPageCountChangeRef.current?.(Math.floor(opened.numPages));
        }
      } catch (caught) {
        if (cancelled) return;
        // A host may cover this failure with page images, so the console is the
        // only place that says why; pdf.js puts the HTTP status on the error.
        console.warn("[pdf] The document could not be opened", caught);
        setLoadError({
          documentUrl,
          message:
            caught instanceof Error
              ? caught.message
              : t("This document could not be opened."),
        });
        onLoadErrorRef.current?.();
      }
    })();

    return () => {
      cancelled = true;
      // Release the worker's copy of the file; without this each opened
      // document leaks a worker port for the life of the session.
      void task?.destroy();
    };
  }, [
    disableAutoFetch,
    disableStream,
    documentUrl,
    rangeChunkSize,
    t,
  ]);

  // -- width ---------------------------------------------------------------

  useLayoutEffect(() => {
    committedWidthRef.current = pageWidth;
    const anchor = resizeAnchorRef.current;
    resizeAnchorRef.current = null;
    const root = scrollRef.current;
    if (!root || !anchor || anchor.doc !== doc) return;
    const page = root.querySelector<HTMLElement>(
      `[data-reader-unit="${anchor.locator}"]`,
    );
    if (!page) return;
    const rect = page.getBoundingClientRect();
    // Restore after the new page heights commit, before paint or the visible
    // locator effect can report the page at the old pixel scroll position.
    root.scrollTop = Math.max(
      0,
      root.scrollTop +
        rect.top -
        root.getBoundingClientRect().top +
        anchor.fraction * rect.height -
        anchor.viewportOffset,
    );
  }, [doc, pageWidth]);

  useEffect(() => {
    const element = scrollRef.current;
    if (!element) return;
    const measure = () => {
      // Leave room for the scrollbar gutter and the page's own margin.
      const available = element.clientWidth - horizontalPadding * 2;
      const nextWidth = Math.max(240, Math.min(maxPageWidth, available));
      if (nextWidth === committedWidthRef.current) {
        // A resize can return to the committed width before React renders.
        // Do not leave an unused anchor to override a later user scroll.
        resizeAnchorRef.current = null;
      } else if (doc && !resizeAnchorRef.current) {
        const rootRect = element.getBoundingClientRect();
        const pages =
          element.querySelectorAll<HTMLElement>("[data-reader-unit]");
        for (const page of pages) {
          const rect = page.getBoundingClientRect();
          if (rect.height <= 0 || rect.bottom <= rootRect.top) continue;
          if (rect.top >= rootRect.bottom) break;
          // The first visible page anchors the viewport's top edge. Keep the
          // point in page coordinates, plus any padding/gap above that page.
          // Coalesced notifications retain this anchor until the width commits.
          resizeAnchorRef.current = {
            doc,
            locator: page.dataset.readerUnit!,
            fraction: Math.max(0, (rootRect.top - rect.top) / rect.height),
            viewportOffset: Math.max(0, rect.top - rootRect.top),
          };
          break;
        }
      }
      setPageWidth(nextWidth);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [doc, horizontalPadding, maxPageWidth]);

  // -- which page is on screen --------------------------------------------

  /**
   * Track the page on screen from scroll position, measured directly.
   *
   * Deliberately not an `IntersectionObserver`. That was the first
   * implementation and it does not fire at all in some embedded browsers — which
   * silently froze the render window at page 1, so scrolling to page 10 showed a
   * blank placeholder forever. Rect maths on a throttled scroll event has no
   * such dependency, and "which page covers the most of the viewport" is a
   * question it answers directly.
   *
   * `renderedWidth` is a dependency because zoom changes every page's height
   * without necessarily scrolling: the page covering the viewport has to be
   * measured again so newly visible pages join the render window.
   */
  useEffect(() => {
    const root = scrollRef.current;
    if (!root || !doc) return;

    let frame = 0;
    const measure = () => {
      frame = 0;
      const rootRect = root.getBoundingClientRect();
      const pages = root.querySelectorAll<HTMLElement>("[data-reader-unit]");
      let best: { locator: number; covered: number } | null = null;
      for (const page of pages) {
        const rect = page.getBoundingClientRect();
        const covered =
          Math.min(rect.bottom, rootRect.bottom) -
          Math.max(rect.top, rootRect.top);
        if (covered <= 0) continue;
        const locator = Number(page.dataset.readerUnit ?? "0");
        if (!locator) continue;
        if (!best || covered > best.covered) best = { locator, covered };
      }
      if (best)
        setVisibleLocator((current) =>
          current === best.locator ? current : best.locator,
        );
    };

    const onScroll = () => {
      // One measurement per frame: a fast flick fires scroll dozens of times and
      // each measurement walks every page element.
      if (!frame) frame = window.requestAnimationFrame(measure);
    };

    measure();
    root.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      root.removeEventListener("scroll", onScroll);
      if (frame) window.cancelAnimationFrame(frame);
    };
  }, [doc, renderedWidth, unitTotal]);

  useEffect(() => {
    onVisibleLocatorChange?.(visibleLocator);
  }, [visibleLocator, onVisibleLocatorChange]);

  /**
   * Which pages hold a canvas: those near the viewport, plus those near an
   * outstanding jump target.
   *
   * The jump anchor matters — a jump to a distant page has to render it *before*
   * its text layer can be searched for the quote, and waiting for the smooth
   * scroll to bring it into view first would time the search out.
   */
  const isActive = useCallback(
    (locator: number) => {
      const near = (anchor: number) =>
        Math.abs(locator - anchor) <= RENDER_MARGIN;
      return near(visibleLocator) || (pendingJump ? near(pendingJump.locator) : false);
    },
    [visibleLocator, pendingJump],
  );

  // -- jumping -------------------------------------------------------------

  const scrollToLocator = useCallback((locator: number) => {
    const root = scrollRef.current;
    if (!root) return false;
    const target = root.querySelector<HTMLElement>(
      `[data-reader-unit="${locator}"]`,
    );
    if (!target) return false;
    // Measured, not `offsetTop`: the nearest positioned ancestor is the reader
    // shell (it is absolutely positioned), not this scroll container, so
    // `offsetTop` is off by the header's height. Rect maths is independent of
    // the offset-parent chain and cannot drift when the chrome above changes.
    const top =
      target.getBoundingClientRect().top -
      root.getBoundingClientRect().top +
      root.scrollTop -
      PDF_PAGE_GAP;
    // Assigned, never animated. Programmatic smooth scrolling is silently a
    // no-op in some embedded browsers, and `scroll-behavior` in CSS would make
    // this assignment inherit that failure — a citation jump that does nothing
    // is far worse than one that does not glide.
    root.scrollTop = Math.max(0, top);
    return true;
  }, []);

  useEffect(() => {
    if (!pendingJump || !doc) return;
    const locator = Math.min(Math.max(1, pendingJump.locator), unitTotal);
    const nonce = pendingJump.nonce;
    const quote = pendingJump.quote;
    let cancelled = false;
    let timer: number | undefined;

    // Scrolling and searching both wait a frame: the jump may have just widened
    // the render window, and the target page needs to exist in the DOM first.
    let scrollTries = 0;
    const run = () => {
      if (cancelled) return;
      if (!scrollToLocator(locator)) {
        // The page div may not be in the DOM for a frame after a jump widens the
        // render window. Bounded, so a locator that never appears (a truncated
        // document, say) cannot spin forever.
        scrollTries += 1;
        if (scrollTries <= 20) timer = window.setTimeout(run, 120);
        else {
          onJumpHandledRef.current?.(locator, false);
          if (releaseJump) setSettledJumpNonce(nonce);
        }
        return;
      }
      onJumpHandledRef.current?.(locator, true);
      // The scroller is now at the landed page even before the next scroll
      // measurement runs. Publishing that here lets a host end a pending jump
      // and keeps the first report after a handoff from naming the page the
      // jump started on.
      setVisibleLocator((current) => (current === locator ? current : locator));
      if (paintedLocatorsRef.current.has(locator)) {
        onPagePaintedRef.current?.(locator);
      }
      if (!quote) {
        if (releaseJump) {
          timer = window.setTimeout(() => setSettledJumpNonce(nonce), 250);
        }
        return;
      }
      let attempts = 0;
      const findQuote = () => {
        if (cancelled) return;
        attempts += 1;
        const root = scrollRef.current;
        const page = root?.querySelector<HTMLElement>(
          `[data-reader-unit="${locator}"]`,
        );
        const layer = page?.querySelector<HTMLElement>(".textLayer");
        if (layer && layer.childElementCount > 0) {
          const range = domRangeForQuote(layer, quote);
          const box = page?.getBoundingClientRect();
          if (range && box) {
            const rects = normaliseRects([...range.getClientRects()], {
              left: box.left,
              top: box.top,
              width: box.width,
              height: box.height,
            });
            if (rects.length) {
              setFlash({ nonce, locator, rects });
              if (releaseJump) setSettledJumpNonce(nonce);
              return;
            }
          }
        }
        // Keep trying on a miss rather than giving up: a text layer is populated
        // progressively, so "has some children" does not mean "has all of them"
        // — a quote spanning a not-yet-rendered span would be lost forever if
        // the first non-empty poll were treated as final. Bounded, so a quote
        // that genuinely is not on the page (an image caption, a scan) stops
        // polling; the page is still scrolled into view, which is the useful
        // part of the request.
        if (attempts < 25) timer = window.setTimeout(findQuote, 120);
        else if (releaseJump) setSettledJumpNonce(nonce);
      };
      timer = window.setTimeout(findQuote, 140);
    };
    timer = window.setTimeout(run, 0);

    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [pendingJump, doc, unitTotal, releaseJump, scrollToLocator]);

  // Tagged with the nonce that produced it, so the previous jump's highlight is
  // superseded by derivation — no timer, and no way for a stale highlight to
  // outlive the request behind it. The mark itself persists until then; see the
  // `dt-reader-flash` rules for why it does not fade out.
  const activeFlash =
    flash && jump && flash.nonce === jump.nonce ? flash : null;

  // -- selection -----------------------------------------------------------

  const handlePointerUp = useCallback(() => {
    const selection = window.getSelection();
    if (!selection || selection.isCollapsed || selection.rangeCount === 0) {
      onSelection(null);
      return;
    }
    const range = selection.getRangeAt(0);
    const root = scrollRef.current;
    if (!root || !root.contains(range.commonAncestorContainer)) {
      onSelection(null);
      return;
    }
    const quote = cleanQuote(selection.toString());
    if (!quote) {
      onSelection(null);
      return;
    }

    // Attribute the selection to the page it started on, and measure against
    // that page's box so the rects are in its own normalised space.
    const startElement =
      range.startContainer.nodeType === Node.ELEMENT_NODE
        ? (range.startContainer as HTMLElement)
        : range.startContainer.parentElement;
    const page = startElement?.closest<HTMLElement>("[data-reader-unit]");
    const locator = locatorOfSelection([
      Number(page?.dataset.readerUnit ?? "0") || null,
    ]);
    if (!page || !locator) {
      onSelection(null);
      return;
    }

    const box = page.getBoundingClientRect();
    const clientRects = [...range.getClientRects()];
    const rects = normaliseRects(clientRects, {
      left: box.left,
      top: box.top,
      width: box.width,
      height: box.height,
    });
    if (!rects.length) {
      onSelection(null);
      return;
    }
    const last = clientRects[clientRects.length - 1];
    const text = selectionTextWithoutLineNumbers(range);
    onSelection({
      locator,
      quote,
      ...(text ? { text } : {}),
      rects,
      anchor: { x: last.left + last.width / 2, y: last.top },
    });
  }, [onSelection]);

  // -- render --------------------------------------------------------------

  if (error) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-2 px-8 text-center">
        <p className="text-[13px] font-medium text-[var(--foreground)]">
          {t("This document could not be opened.")}
        </p>
        <p className="max-w-[420px] text-[12px] text-[var(--muted-foreground)]">
          {error}
        </p>
      </div>
    );
  }

  return (
    <div
      ref={attachScrollElement}
      onMouseUp={handlePointerUp}
      data-reader-pdf-surface=""
      role={scrollRole}
      tabIndex={scrollTabIndex}
      aria-label={scrollAriaLabel}
      // The desk the pages lie on. This was `bg-[var(--muted)]/40`, which
      // compiles to nothing here — a var() colour has no channels for the
      // `/NN` modifier to reach into, so the rule was dropped and the desk
      // rendered the same white as the paper on it. `--secondary` is the
      // token for exactly this: one step back from the page.
      className={`dt-reader-scroll h-full overflow-x-auto overflow-y-auto overscroll-contain bg-[var(--secondary)] px-6 py-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-[var(--ring)]${
        className ? ` ${className}` : ""
      }`}
    >
      {!doc ? (
        <div className="flex h-full items-center justify-center gap-2 text-[12px] text-[var(--muted-foreground)]">
          <Loader2 size={14} className="animate-spin" />
          {t("Opening document…")}
        </div>
      ) : (
        <div
          // `w-max` makes the page itself define the scrollable width once zoom
          // overflows the viewport, so the scroll origin is the page's left
          // edge instead of a centred gutter. `min-w-full` keeps a zoomed-out
          // page centred instead of letting the column collapse to its width.
          className="flex w-max min-w-full flex-col items-center"
          style={{ gap: PDF_PAGE_GAP }}
        >
          {Array.from({ length: unitTotal }, (_, index) => index + 1).map(
            (locator) => (
              <PdfPage
                key={locator}
                doc={doc}
                locator={locator}
                width={renderedWidth}
                fallbackRatio={fallbackRatio}
                active={isActive(locator)}
                retain={Math.abs(locator - visibleLocator) <= RETAIN_MARGIN || isActive(locator)}
                annotations={annotations}
                highlightedAnnotationId={highlightedAnnotationId}
                flashRects={
                  activeFlash?.locator === locator
                    ? activeFlash.rects
                    : undefined
                }
                onAnnotationClick={onAnnotationClick}
                onPainted={() => handlePagePainted(locator)}
                onUnpainted={() => handlePageUnpainted(locator)}
                onPaintFailed={() => onPagePaintFailed?.(locator)}
              />
            ),
          )}
        </div>
      )}
    </div>
  );
}
