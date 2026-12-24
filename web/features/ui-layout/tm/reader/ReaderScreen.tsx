// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

// Titles use the self-hosted OFL serif faces. The root layout ships only
// the sans faces, so the reader pulls in its own serif @font-face CSS (like
// TextUnitView) plus its typography layer from the theme/font directory.
import "@fontsource-variable/source-serif-4";
import "@/app/themes/fonts/noto-serif-sc.css";
import "@/app/themes/reader.css";

import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useContext,
  type CSSProperties,
  type ReactNode,
} from "react";
import {
  ArrowLeft,
  BookOpen,
  ChevronLeft,
  ChevronRight,
  CornerUpLeft,
  ExternalLink,
  FileText,
  Image as ImageIcon,
  ListTree,
  Loader2,
  Minus,
  MoreHorizontal,
  Plus,
  Rows3,
  Scaling,
  ScrollText,
  X,
} from "lucide-react";
import { useTranslation } from "react-i18next";

import { useDevice } from "@/hooks/useDevice";
import Tooltip from "@/shared/ui/Tooltip";
import { AppShellContext } from "@/context/AppShellContext";
import {
  PDF_PAGE_GAP,
  PdfDocumentView,
  READER_PDF_RANGE_CHUNK_SIZE,
  type JumpRequest,
} from "@/features/ui-layout/tm/reader/PdfDocumentView";
import {
  LocalReaderFontSizeStore,
  LocalReaderLayoutStore,
  LocalReaderModeStore,
  LocalReaderPositionStore,
  READER_FONT_SIZES,
  ReaderBookCatalog,
  ReaderImageGallery,
  ReaderImagePng,
  type ReaderBook,
  type ReaderCatalogChapter,
  type ReaderCatalogSection,
  type ReaderCatalogToc,
  type ReaderDataSource,
  type ReaderFontSize,
  type ReaderFontSizeStore,
  type ReaderLayoutMode,
  type ReaderLayoutStore,
  type ReaderModeStore,
  type ReaderPageRef,
  type ReaderPositionStore,
  type ReaderToc,
  type ReaderViewMode,
} from "@/lib/reader";

import { PageTapZones } from "./PageTapZones";
import { ReaderPageView } from "./ReaderPageView";
import { ReaderImageViewer } from "./ReaderImageViewer";
import {
  ReaderHeaderFit,
  type ReaderHeaderAction,
  type ReaderHeaderFitOptions,
} from "./ReaderHeaderFit";
import { ReaderHeaderMenu, type ReaderHeaderMenuItem } from "./ReaderHeaderMenu";
import { useReaderPages } from "./useReaderPages";
import { useReadingAnchor } from "./useReadingAnchor";
import {
  useCtrlWheelZoom,
  useCtrlZoomKeys,
  useMiddleButtonPan,
} from "./useReaderZoomInput";
import { useScrollPageTracker } from "./useScrollPageTracker";

const defaultModeStore = new LocalReaderModeStore();
const defaultLayoutStore = new LocalReaderLayoutStore();
const defaultPositionStore = new LocalReaderPositionStore();
const defaultFontSizeStore = new LocalReaderFontSizeStore();

const ORIGINAL_ZOOM_MIN = 50;
const ORIGINAL_ZOOM_MAX = 300;
const ORIGINAL_ZOOM_STEP = 25;
const ORIGINAL_ZOOM_FIT = 100;
// A zoom gesture re-lays out every page; the scroll tracker is deaf for this
// long afterwards so that reflow is never mistaken for a page turn.
const ZOOM_GESTURE_SETTLE_MS = 300;
const READER_HEADER_HEIGHT = 44;
const READER_HEADER_HIDE_THRESHOLD = 24;
/**
 * How long the background PDF may take before the reader quietly stays on the
 * page images. The measured handoff is 5–6 s on a large scan; this leaves room
 * for a slower link without leaving a half-loaded PDF fetching forever.
 */
const PDF_BACKGROUND_TIMEOUT_MS = 30_000;
const NO_PAGES: ReadonlySet<number> = new Set();
const NO_PAGE_IMAGES: ReadonlyMap<string, "shown" | "failed"> = new Map();
// The server has no storage, so these are both the server render and the
// first client render. The hydration effect below replaces them with the
// learner's stored choices before the browser paints.
const DEFAULT_VIEW_MODE: ReaderViewMode = "reflow";
const DEFAULT_LAYOUT_MODE: ReaderLayoutMode = "scroll";
const DEFAULT_FONT_SIZE: ReaderFontSize = 100;
// jsdom has no layout, so an unmeasured header keeps the wide arrangement the
// existing reader tests and first paint expect. A real browser replaces this
// with the measured container width before the first paint.
const READER_HEADER_FALLBACK_WIDTH = 1024;

/**
 * The point that must stay under the same screen position after the original
 * page is rescaled. A pointer-anchored zoom keeps the line under the cursor;
 * without a pointer (toolbar zoom) the relative scroll offset is kept instead,
 * which leaves the current page in the viewport.
 */
type ZoomAnchor =
  | { kind: "ratio"; ratio: number }
  | {
      kind: "pointer";
      x: number;
      y: number;
      left: number;
      top: number;
      width: number;
      height: number;
    };

export interface ReaderScreenProps {
  bookId: string;
  dataSource: ReaderDataSource;
  initialPageId?: string | null;
  userId?: string | null;
  /** The page a citation opened; marked in the column and reachable again. */
  citedPageId?: string | null;
  /** Side-panel presentation: the contents drawer overlays the 440px column. */
  compact?: boolean;
  /** "Full screen": hand the current page to the full-screen reader. */
  onOpenInLibrary?: (pageId: string) => void;
  /** "View in knowledge base": open this book's catalogue entry. */
  onViewInLibrary?: () => void;
  modeStore?: ReaderModeStore;
  layoutStore?: ReaderLayoutStore;
  positionStore?: ReaderPositionStore;
  fontSizeStore?: ReaderFontSizeStore;
  onBack?: () => void;
  onPageChange?: (pageId: string) => void;
}

function pagesOf(toc: ReaderToc | null): ReaderPageRef[] {
  return toc?.pages ?? [];
}

function pageRef(pageNumber: number): ReaderPageRef {
  return {
    id: String(pageNumber),
    title: "",
    chapterId: "",
    chapterTitle: "",
    index: pageNumber - 1,
  };
}

/**
 * The reading page list may stop before a citation's page.
 *
 * The catalogue carries `page_count` for most books, but not all of them. A
 * citation still names a real page, so the list is extended up to the
 * requested number instead of silently falling back to page one. A list that
 * already has its own page identities is left untouched.
 */
export function tocWithRequestedPage(
  toc: ReaderToc,
  request: string | null | undefined,
): ReaderToc {
  const value = request?.trim();
  const number = Number(value);
  if (toc.complete || !value || !Number.isSafeInteger(number) || number < 1) return toc;
  const pages = toc.pages;
  if (pages.some((page) => page.id === value)) return toc;
  const pageOnly = pages.every((page, index) => page.id === String(index + 1) && !page.title);
  if (!pageOnly || number <= pages.length) return toc;

  const additions = Array.from(
    { length: number - pages.length },
    (_, index) => pageRef(pages.length + index + 1),
  );
  return { ...toc, pages: [...pages, ...additions] };
}

/**
 * Resize a page-only reading list to the page count the PDF actually has.
 *
 * A book record may omit `page_count`, in which case the source still reports
 * one page. PDF.js knows the real count, so the original view was rendering
 * every page while the header, contents and position model stopped at one.
 * The count can also be too high: a catalogue that promises 20 pages for a
 * 10-page PDF, or a deep link that extended the list far past the document
 * (`tocWithRequestedPage`), would otherwise leave the header saying `11/20`
 * and "next page" dead on the real last page. Pages that already carry their
 * own identities are left alone; the PDF viewer still uses `numPages` for its
 * own numbering.
 */
export function tocWithPageCount(toc: ReaderToc, count: number): ReaderToc {
  if (!Number.isSafeInteger(count) || count < 1) return toc;
  const pages = toc.pages;
  const catalog = catalogWithinPageCount(toc.catalog, count);
  const withCatalog = (next: ReaderToc): ReaderToc =>
    catalog === toc.catalog ? next : { ...next, catalog };
  // A document shorter than the catalogue is a fact regardless of how the
  // pages are identified: the page past the PDF's end cannot be read, so it
  // must leave the header, pager and contents. Titled pages keep their own
  // ids and titles; only the phantom tail is dropped.
  if (count < pages.length) {
    return withCatalog({ ...toc, pages: pages.slice(0, count) });
  }
  const pageOnly = pages.every(
    (page, index) => page.id === String(index + 1) && !page.title,
  );
  if (!pageOnly) return withCatalog(toc);
  if (count === pages.length) return withCatalog(toc);
  const additions = Array.from(
    { length: count - pages.length },
    (_, index) => pageRef(pages.length + index + 1),
  );
  return withCatalog({ ...toc, pages: [...pages, ...additions] });
}

/**
 * Drop the catalog's entries past the document's last page.
 *
 * The drawer navigates by the `startPage`/`page` numbers it was built with,
 * so a chapter or section opening past the PDF's end would still be clickable
 * and would activate a page id the trimmed reading list no longer contains.
 * Its open-ended ranges are clamped too, so the highlighted chapter cannot
 * claim pages the document does not have.
 */
function catalogWithinPageCount(
  catalog: ReaderCatalogToc | null | undefined,
  count: number,
): ReaderCatalogToc | null | undefined {
  if (!catalog) return catalog;
  let changed = false;
  const chapters: ReaderCatalogChapter[] = [];
  for (const chapter of catalog.chapters) {
    if (chapter.startPage !== null && chapter.startPage > count) {
      changed = true;
      continue;
    }
    const endPage =
      chapter.endPage !== null && chapter.endPage > count
        ? count
        : chapter.endPage;
    const sections = chapter.sections.filter(
      (section) => section.page === null || section.page <= count,
    );
    if (endPage !== chapter.endPage || sections.length !== chapter.sections.length) {
      changed = true;
      chapters.push({ ...chapter, endPage, sections });
    } else {
      chapters.push(chapter);
    }
  }
  const pageCount =
    catalog.pageCount !== null && catalog.pageCount > count
      ? count
      : catalog.pageCount;
  if (pageCount !== catalog.pageCount) changed = true;
  return changed ? { ...catalog, chapters, pageCount } : catalog;
}

function requestedPage(
  pages: ReaderPageRef[],
  request: string | null | undefined,
): ReaderPageRef | null {
  const value = request?.trim();
  if (!value) return pages[0] ?? null;
  const byId = pages.find((page) => page.id === value);
  if (byId) return byId;
  // A citation may carry a printed page number rather than an internal id.
  const number = Number(value);
  return Number.isSafeInteger(number) && number > 0 ? pages[number - 1] ?? null : pages[0] ?? null;
}

function findPageElement(root: HTMLElement | null, pageId: string): HTMLElement | null {
  if (!root) return null;
  return (
    Array.from(root.querySelectorAll<HTMLElement>("[data-reader-page-id]")).find(
      (element) => element.dataset.readerPageId === pageId,
    ) ?? null
  );
}

/** What a learner can still do with a file that the reader could not open. */
function FileFailureActions({
  book,
  onRetry,
}: {
  book: ReaderBook | null;
  /** Absent if trying again cannot help. */
  onRetry?: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="flex flex-wrap gap-2 text-[12.5px]">
      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="rounded-lg border border-[var(--border)] px-3 py-1.5 hover:bg-[var(--muted)]"
        >
          {t("Retry")}
        </button>
      ) : null}
      {book?.fileUrl ? (
        <a
          href={book.fileUrl}
          download={book.title}
          className="rounded-lg border border-[var(--border)] px-3 py-1.5 hover:bg-[var(--muted)]"
        >
          {t("Download")}
        </a>
      ) : null}
    </div>
  );
}

/**
 * The reader surface: a continuous column of pages by default, with an
 * optional one-page-at-a-time mode, per-page reflow/original rendering, the
 * quality fallback, the table of contents, and keyboard paging. Data and
 * preferences come from the route wrapper so both can be swapped in tests.
 */
export function ReaderScreen({
  bookId,
  dataSource,
  initialPageId,
  userId = null,
  citedPageId = null,
  compact = false,
  onOpenInLibrary,
  onViewInLibrary,
  modeStore = defaultModeStore,
  layoutStore = defaultLayoutStore,
  positionStore = defaultPositionStore,
  fontSizeStore = defaultFontSizeStore,
  onBack,
  onPageChange,
}: ReaderScreenProps) {
  const { t } = useTranslation();
  const { isMobile } = useDevice();
  const appShell = useContext(AppShellContext);
  const setSidebarAutoCollapsed = appShell?.setSidebarAutoCollapsed;
  // The full-screen desktop reader keeps its header in flow; the side panel
  // and phones overlay it so a narrow column loses no height while reading.
  const autoHide = compact || isMobile;
  const [book, setBook] = useState<ReaderBook | null>(null);
  const presentsFiles = dataSource.presentsFiles === true;
  const [toc, setToc] = useState<ReaderToc | null>(null);
  const [activePageId, setActivePageId] = useState<string | null>(
    initialPageId?.trim() || null,
  );
  // Storage is browser-only: reading it in a state initializer makes the
  // client's first render disagree with the server's (hydration). Start from
  // the same defaults the server rendered; the layout effect below reads the
  // stored choices once mounted and updates before paint.
  const [chosenMode, setMode] = useState<ReaderViewMode>(DEFAULT_VIEW_MODE);
  const [layout, setLayout] = useState<ReaderLayoutMode>(DEFAULT_LAYOUT_MODE);
  const [fontSize, setFontSize] = useState<ReaderFontSize>(DEFAULT_FONT_SIZE);
  // A file has one view, whatever the learner chose for books.
  const mode: ReaderViewMode = !presentsFiles
    ? chosenMode
    : book?.fileView === "text"
      ? "reflow"
      : "original";
  // Original-mode zoom is deliberately session state: every book opens at
  // fit-to-width and nothing is written to storage.
  const [originalZoom, setOriginalZoom] = useState(ORIGINAL_ZOOM_FIT);
  const [viewer, setViewer] = useState<{
    key: string;
    triggerKey: string;
    trigger: HTMLElement;
  } | null>(null);
  const [loadingBook, setLoadingBook] = useState(true);
  const [error, setError] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  // A PDF that failed to open or timed out is remembered per book so the
  // original view settles on the page images instead of retrying forever.
  const [pdfFailedBookId, setPdfFailedBookId] = useState<string | null>(null);
  // The PDF of a file that takes long is still waited for, but a page that has
  // no image by then says so.
  const [pdfLateBookId, setPdfLateBookId] = useState<string | null>(null);
  // Pages PDF.js opened the document for but could not draw.
  const [unpaintable, setUnpaintable] = useState<ReadonlySet<number>>(NO_PAGES);
  // What came of the page images of this file; the server draws none of a broken one.
  const [pageImages, setPageImages] =
    useState<ReadonlyMap<string, "shown" | "failed">>(NO_PAGE_IMAGES);
  const [pdfCountedBookId, setPdfCountedBookId] = useState<string | null>(null);
  // The book whose PDF document has taken over the reading column. Keyed by
  // book so a replaced book never inherits the previous one's handoff.
  const [pdfSwappedBookId, setPdfSwappedBookId] = useState<string | null>(
    null,
  );
  // The page a navigation control asked the PDF view to bring into view.
  // Visible-locator reports that merely follow scrolling never set this.
  const [pdfJump, setPdfJump] = useState<JumpRequest | null>(null);
  // The PDF's scroll element while it is still under the page images. The
  // reading scroll ref belongs to the visible page-image column until swap.
  const pdfViewportRef = useRef<HTMLDivElement>(null);
  // The last page a jump actually scrolled to. A canvas painted because the
  // jump widened the render window is not proof that the PDF is showing it.
  const pdfLandedLocatorRef = useRef<number | null>(null);
  // The page the PDF view has not yet reached. Reports from its initial
  // position (page 1) must not undo a citation deep link while it scrolls.
  const pdfPendingLocatorRef = useRef<number | null>(null);
  const pdfJumpNonceRef = useRef(0);
  // The PDF names the page that covers most of the view, the page images the
  // one under the top edge. So taking over can name another page although
  // nothing moved: while this is set, the page stays until the learner scrolls.
  const pdfArrivedRef = useRef(false);
  const pdfVisibleLocatorRef = useRef<number | null>(null);
  // The drawer starts closed in every layout; the header button opens it and
  // the choice is not remembered across mounts.
  const [tocOpen, setTocOpen] = useState(false);
  // Chapter sections start collapsed. The chapter that contains the reading
  // position is expanded on demand instead, and an explicit toggle wins for
  // the rest of this drawer visit.
  const [chapterToggles, setChapterToggles] = useState<Record<string, boolean>>(
    {},
  );
  const tocTreeId = useId();
  const [scrollNonce, setScrollNonce] = useState(0);
  // Null means the field is not being edited, so it follows the page the
  // reader is on while scrolling. A typed draft survives until Enter,
  // Escape, or blur resolves it.
  const [pageDraft, setPageDraft] = useState<string | null>(null);
  // The drawer is chapter-only: `loading` shows the build spinner, `ready`
  // draws the tree, `none` means this book has no catalog, and `failed`
  // offers a retry.
  const [catalogState, setCatalogState] = useState<
    "loading" | "ready" | "none" | "failed"
  >("loading");
  const [toast, setToast] = useState<{ message: string; undo?: () => void } | null>(
    null,
  );
  const [menuOpen, setMenuOpen] = useState(false);
  const [headerWidth, setHeaderWidth] = useState(READER_HEADER_FALLBACK_WIDTH);
  const [headerHidden, setHeaderHidden] = useState(false);
  const headerHiddenRef = useRef(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const headerRef = useRef<HTMLElement>(null);
  const menuTriggerRef = useRef<HTMLButtonElement>(null);
  const menuOpenRef = useRef(menuOpen);
  const lastScrollTopRef = useRef(0);
  const scrollAccumulatorRef = useRef(0);
  // A page turn scrolls a paged reader back to the top. That programmatic
  // scroll must not count as the learner scrolling up, or it would reveal the
  // header the page turn just hid.
  const suppressRevealAtTopRef = useRef(false);
  const currentTocItemRef = useRef<HTMLButtonElement>(null);
  const currentTocSectionRef = useRef<HTMLButtonElement>(null);
  const activePageIdRef = useRef<string | null>(activePageId);
  const initialRequest = useRef(initialPageId?.trim() || null);
  const bookIdRef = useRef(bookId);
  const layoutRef = useRef(layout);
  const scrollTargetRef = useRef<{ pageId: string; into: number } | null>(null);
  const zoomAnchorRef = useRef<ZoomAnchor | null>(null);
  const zoomGestureAtRef = useRef(Number.NEGATIVE_INFINITY);
  // Wheel steps arrive faster than React re-renders; these refs keep each
  // gesture stepping from the value the previous step just produced.
  const originalZoomRef = useRef(originalZoom);
  const fontSizeRef = useRef(fontSize);
  const restoreFocusRef = useRef<string | null>(null);
  const restoreTriggerRef = useRef<HTMLElement | null>(null);
  // The page-image column owns keyboard focus in scroll mode; the handoff
  // unmounts it, so carry focus to the PDF column that replaces it.
  const pdfFocusCarryRef = useRef(false);
  const toastTimer = useRef<number | null>(null);
  // Invalidates catalog responses that belong to a replaced book or attempt.
  const catalogAttemptRef = useRef(0);
  // One catalog request at a time: a retry must never add a concurrent build.
  const catalogRequestRef = useRef(false);
  // Aborts the replaced book's catalog request instead of leaving it running.
  const catalogAbortRef = useRef<AbortController | null>(null);
  const { entries, loadPage, loadReflow } = useReaderPages(dataSource, bookId);
  const loadText = dataSource.getReflowPages ? loadReflow : undefined;
  // PDF.js's real page count, tagged with the book it belongs to. A catalogue
  // can overstate it, so page lists built later (a deep link, the chapter
  // tree) are capped instead of re-growing past the document's last page.
  const pdfPageCountRef = useRef<{ bookId: string; count: number } | null>(null);
  // The original view starts on the server's page images and hands over to the
  // raw PDF once that document and the current page are both ready.
  const pdfBook = mode === "original" && Boolean(book?.originalPdfUrl);
  const pdfFailed = pdfFailedBookId === bookId;
  // Without page images to start on, the PDF owns the column at once.
  const pdfOnly = presentsFiles && !book?.hasPageImages;
  const pdfSwapped =
    pdfBook && (pdfOnly ? !pdfFailed : pdfSwappedBookId === bookId);
  // The page images own navigation while their column is the visible one.
  const pdfOnImages = pdfBook && !pdfFailed && !pdfSwapped;
  // Mount the PDF surface for the whole original-view lifetime, including the
  // page-image phase: it loads, jumps and paints underneath the page image.
  const pdfMounted = pdfBook && !pdfFailed;

  // A full-page reader on a wide screen is a reading surface, so the app's
  // navigation rail steps aside while it is open. This is a transient flag:
  // the learner's saved sidebar preference is untouched, and leaving the
  // reader restores whatever the rail was before. The side panel beside chat
  // and phones keep the shell as it was.
  useEffect(() => {
    if (compact || isMobile || !setSidebarAutoCollapsed) return;
    setSidebarAutoCollapsed(true);
    return () => setSidebarAutoCollapsed(false);
  }, [compact, isMobile, setSidebarAutoCollapsed]);

  useLayoutEffect(() => {
    layoutRef.current = layout;
  }, [layout]);

  useLayoutEffect(() => {
    headerHiddenRef.current = headerHidden;
  }, [headerHidden]);

  const setHeaderHiddenState = useCallback(
    (hidden: boolean) => {
      scrollAccumulatorRef.current = 0;
      const next = autoHide && hidden;
      if (headerHiddenRef.current === next) return;
      headerHiddenRef.current = next;
      setHeaderHidden(next);
    },
    [autoHide],
  );

  const showHeader = useCallback(() => {
    setHeaderHiddenState(false);
  }, [setHeaderHiddenState]);

  const hideHeader = useCallback(() => {
    setHeaderHiddenState(true);
  }, [setHeaderHiddenState]);

  const toggleHeader = useCallback(() => {
    setHeaderHiddenState(!headerHiddenRef.current);
  }, [setHeaderHiddenState]);

  // Leaving auto-hide (a resize, or the panel opening full screen) brings the
  // header back; flow mode never starts with it tucked away.
  useEffect(() => {
    // The breakpoint change is an external signal; mirroring it into the
    // header's state is what keeps flow mode from inheriting a hidden header.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (!autoHide) showHeader();
  }, [autoHide, showHeader]);

  useLayoutEffect(() => {
    // A stale open state would keep the header from auto-hiding while the
    // learner is scrolling.
    menuOpenRef.current = menuOpen;
  }, [menuOpen]);

  // The header decides on its own width, not the window's: the side panel is
  // roughly a third of a desktop window and a phone route is the whole screen.
  useLayoutEffect(() => {
    const element = headerRef.current;
    if (!element) return;
    const measure = () => {
      const width = Math.max(
        element.clientWidth,
        element.getBoundingClientRect().width,
      );
      setHeaderWidth(width > 0 ? width : READER_HEADER_FALLBACK_WIDTH);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width ?? 0;
      setHeaderWidth(width > 0 ? width : READER_HEADER_FALLBACK_WIDTH);
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  // Reading tucks the header away in the side panel and on phones: a sustained
  // downward scroll past the threshold hides it, and any upward movement
  // brings it back. Those presentations overlay the header, so hiding it never
  // changes how tall the reading column is. The full-screen desktop reader
  // keeps the header in flow and leaves it alone.
  useEffect(() => {
    if (!autoHide) return;
    const element = scrollRef.current;
    if (!element) return;
    lastScrollTopRef.current = element.scrollTop;
    const onScroll = () => {
      const top = element.scrollTop;
      const previous = lastScrollTopRef.current;
      lastScrollTopRef.current = top;
      const delta = top - previous;

      if (suppressRevealAtTopRef.current && top <= 0) {
        suppressRevealAtTopRef.current = false;
        return;
      }
      suppressRevealAtTopRef.current = false;

      // The top of a continuous scroll is a fixed anchor: it always shows.
      if (top <= 0 && layoutRef.current === "scroll") {
        showHeader();
        return;
      }
      if (menuOpenRef.current || headerRef.current?.contains(document.activeElement)) {
        scrollAccumulatorRef.current = 0;
        return;
      }
      if (delta < 0) {
        showHeader();
        return;
      }
      if (delta <= 0) return;
      scrollAccumulatorRef.current += delta;
      if (scrollAccumulatorRef.current >= READER_HEADER_HIDE_THRESHOLD) {
        setHeaderHiddenState(true);
      }
    };
    element.addEventListener("scroll", onScroll, { passive: true });
    return () => element.removeEventListener("scroll", onScroll);
  }, [autoHide, pdfSwapped, setHeaderHiddenState, showHeader]);

  useEffect(() => {
    initialRequest.current = initialPageId?.trim() || null;
  }, [bookId, initialPageId]);

  const clearToast = useCallback(() => {
    if (toastTimer.current !== null) {
      window.clearTimeout(toastTimer.current);
      toastTimer.current = null;
    }
    setToast(null);
  }, []);

  const showToast = useCallback(
    (message: string, undo?: () => void) => {
      if (toastTimer.current !== null) window.clearTimeout(toastTimer.current);
      setToast({ message, undo });
      toastTimer.current = window.setTimeout(() => {
        toastTimer.current = null;
        setToast(null);
      }, 4000);
    },
    [],
  );

  useEffect(
    () => () => {
      if (toastTimer.current !== null) window.clearTimeout(toastTimer.current);
    },
    [],
  );

  const requestScroll = useCallback((pageId: string, into = 0) => {
    scrollTargetRef.current = { pageId, into };
    setScrollNonce((nonce) => nonce + 1);
  }, []);

  /**
   * Ask the PDF view to bring one 1-based page into view.
   *
   * The nonce makes a repeat of the same target (a TOC click on the page
   * already showing) still run. The pending locator lets the reader ignore
   * the PDF's first "page 1 is visible" report until a deep-link jump lands.
   */
  const requestPdfPage = useCallback((locator: number) => {
    if (!Number.isFinite(locator)) return;
    const page = Math.round(locator);
    if (page < 1) return;
    pdfPendingLocatorRef.current = page;
    pdfLandedLocatorRef.current = null;
    pdfArrivedRef.current = false;
    pdfJumpNonceRef.current += 1;
    setPdfJump({ locator: page, nonce: pdfJumpNonceRef.current });
  }, []);

  const scrollToTop = useCallback(() => {
    const element = scrollRef.current;
    if (!element) return;
    if (typeof element.scrollTo === "function") element.scrollTo({ top: 0 });
    else element.scrollTop = 0;
  }, []);

  /**
   * Cap a page-only list at the document's real page count.
   *
   * A deep link or a stale catalogue can extend the list past the PDF's last
   * page; once PDF.js has answered, every later list update is settled against
   * it so the header, pager and contents cannot drift back above the end.
   */
  const settleToc = useCallback(
    (next: ReaderToc): ReaderToc => {
      const known = pdfPageCountRef.current;
      if (!known || known.bookId !== bookId || known.bookId !== next.bookId) {
        return next;
      }
      return tocWithPageCount(next, known.count);
    },
    [bookId],
  );

  /**
   * Clamp a requested page number to the last page PDF.js reported.
   *
   * Without this, a stale `?page=20` on a 10-page PDF would extend the list
   * again and then fall back to page one, taking the reader away from where
   * they were. The clamp names the last id the page list keeps: catalogues
   * may number their pages 10, 20, 30…, so the ordinal count is not a page id.
   */
  const settleRequest = useCallback(
    (
      request: string | null | undefined,
      pages: ReaderPageRef[],
    ): string | null | undefined => {
      const known = pdfPageCountRef.current;
      const value = request?.trim();
      if (!known || known.bookId !== bookId || !value) return request;
      const number = Number(value);
      if (!Number.isSafeInteger(number) || number <= known.count) return request;
      // Page ids are not always ordinals: a catalogue may identify its pages
      // as 10, 20, 30…, in which case the count ("10") names page one. Name
      // the last page the trimmed list actually keeps instead.
      const kept = tocWithPageCount({ bookId, pages }, known.count).pages;
      return kept[kept.length - 1]?.id ?? request;
    },
    [bookId],
  );

  /**
   * Attach the catalog tree without dropping any pages the first paint
   * already listed.
   */
  const applyCatalog = useCallback(
    (catalog: ReaderCatalogToc | null) => {
      if (!catalog) return;
      setToc((previous) => {
        if (!previous || previous.bookId !== bookId || previous.catalog) {
          return previous;
        }
        const upgraded = ReaderBookCatalog.toToc(
          bookId,
          catalog,
          pagesOf(previous).length,
        );
        return settleToc(
          tocWithRequestedPage(
            upgraded,
            settleRequest(initialRequest.current, pagesOf(previous)),
          ),
        );
      });
    },
    [bookId, settleRequest, settleToc],
  );

  /**
   * Ask the source for the chapter tree once, keeping only the newest answer.
   *
   * One request runs at a time: a second call while the previous attempt is
   * still on the wire is ignored, because a second request would start a
   * second backend build. A book change aborts the request it replaces. A
   * response that belongs to a replaced book or a superseded attempt is
   * ignored by the attempt token. The source keeps a Retry-After answer
   * pending internally, so a long backend build stays on the spinner.
   */
  const loadCatalogTree = useCallback(() => {
    if (catalogRequestRef.current) return;
    // The effect that opens the drawer only runs while the state is already
    // "loading", and the retry button sets it before calling. This keeps the
    // effect free of synchronous setState calls.
    if (!dataSource.getTocCatalog) return;
    const abort =
      typeof AbortController === "undefined" ? null : new AbortController();
    catalogAbortRef.current = abort;
    const request = dataSource.getTocCatalog(bookId, abort?.signal);
    const attempt = (catalogAttemptRef.current += 1);
    catalogRequestRef.current = true;
    request
      .then((catalog) => {
        if (attempt !== catalogAttemptRef.current) return;
        if (catalog) {
          applyCatalog(catalog);
          setCatalogState("ready");
          return;
        }
        // A permanent refusal means this book has no usable catalog; a
        // timeout, network error, 429 or exhausted Retry-After earns a retry.
        if (dataSource.tocCatalogPermanent?.(bookId)) {
          setCatalogState("none");
          return;
        }
        setCatalogState(dataSource.tocCatalogFailed?.(bookId) ? "failed" : "none");
      })
      .catch(() => {
        // Still no tree; the retry control asks again.
        if (attempt === catalogAttemptRef.current) setCatalogState("failed");
      })
      .finally(() => {
        // A superseded attempt must not unlock the new book's request.
        if (attempt === catalogAttemptRef.current) {
          catalogRequestRef.current = false;
          catalogAbortRef.current = null;
        }
      });
  }, [applyCatalog, bookId, dataSource]);

  useEffect(() => {
    let alive = true;
    // A replacement book invalidates any catalog answer still on the wire.
    catalogAttemptRef.current += 1;
    // A book, data-source, or retry change invalidates everything on screen;
    // clearing it here is this effect's job rather than a render derivation.
    /* eslint-disable react-hooks/set-state-in-effect */
    setLoadingBook(true);
    setError(false);
    setBook(null);
    setToc(null);
    setPdfFailedBookId(null);
    setPdfLateBookId(null);
    setUnpaintable(NO_PAGES);
    setPageImages(NO_PAGE_IMAGES);
    setPdfSwappedBookId(null);
    setPdfJump(null);
    pdfPendingLocatorRef.current = null;
    pdfArrivedRef.current = false;
    setCatalogState(dataSource.getTocCatalog ? "loading" : "none");
    // Chapter ids are rebuilt per catalog, so a replaced book starts with
    // every chapter folded except the one at its first reading position.
    setChapterToggles({});
    catalogRequestRef.current = false;
    // The previous book's catalog request belongs to a book nobody is
    // reading; abort it so the next book starts from a clean wire.
    catalogAbortRef.current?.abort();
    catalogAbortRef.current = null;
    // The route can change books without remounting this component; drop the
    // previous book's page id and typed page so neither crosses books.
    if (bookIdRef.current !== bookId) {
      bookIdRef.current = bookId;
      // The previous book's PDF count says nothing about this document.
      pdfPageCountRef.current = null;
      setPdfCountedBookId(null);
      activePageIdRef.current = null;
      setActivePageId(null);
      setPageDraft(null);
    }
    /* eslint-enable react-hooks/set-state-in-effect */
    const pendingToc = dataSource.getToc(bookId);
    pendingToc.catch(() => undefined);
    dataSource
      .getBook(bookId)
      .then(async (nextBook) => {
        const gone = nextBook.unavailable && nextBook.unavailable !== "unreadable";
        // A book that is gone has no pages to wait for.
        const nextToc = gone ? { bookId, pages: [], complete: true } : await pendingToc;
        if (!alive) return;
        const request = settleRequest(
          initialRequest.current,
          pagesOf(nextToc),
        );
        const effectiveToc = settleToc(
          tocWithRequestedPage(nextToc, request),
        );
        const target =
          requestedPage(pagesOf(effectiveToc), request) ??
          (effectiveToc.complete ? pagesOf(effectiveToc).at(-1) : null) ??
          null;
        setBook(nextBook);
        setToc(effectiveToc);
        activePageIdRef.current = target?.id ?? null;
        setActivePageId(target?.id ?? null);
        if (nextBook.originalPdfUrl && target) {
          const locator =
            pagesOf(effectiveToc).findIndex((page) => page.id === target.id) + 1;
          if (locator > 0) requestPdfPage(locator);
        }
        // A deep link opens at its page; a plain book link starts at the top.
        if (request && target && layoutRef.current === "scroll") {
          requestScroll(target.id);
        }
      })
      .catch(() => {
        if (alive) setError(true);
      })
      .finally(() => {
        if (alive) setLoadingBook(false);
      });
    return () => {
      alive = false;
    };
  }, [
    bookId,
    dataSource,
    reloadKey,
    requestPdfPage,
    requestScroll,
    settleRequest,
    settleToc,
  ]);

  // The drawer is the only consumer of the catalog. It starts closed in every
  // layout, so the tree is requested when the learner first opens it.
  // `failed` does not auto-retry: the drawer owns a Retry button.
  const wantsCatalog =
    Boolean(toc) &&
    toc?.bookId === bookId &&
    !toc?.catalog &&
    tocOpen &&
    catalogState === "loading";
  useEffect(() => {
    if (!wantsCatalog) return;
    loadCatalogTree();
  }, [loadCatalogTree, wantsCatalog]);

  // Browser back/forward may change ?page without remounting this component.
  // In-app paging updates activePageId first, so only a different URL page
  // moves it. The route is compared to the last one mirrored instead of being
  // re-read whenever the contents arrive: the book load resolves in a passive
  // effect, and a page turn clicked in that same tick would otherwise be
  // undone by the stale route the reader opened at.
  const mirroredRouteRef = useRef({
    bookId,
    pageId: initialPageId?.trim() || null,
  });
  useEffect(() => {
    const requested = initialPageId?.trim() || null;
    const mirrored = mirroredRouteRef.current;
    if (mirrored.bookId === bookId && mirrored.pageId === requested) return;
    if (!requested) {
      mirroredRouteRef.current = { bookId, pageId: null };
      return;
    }
    // The contents have not arrived yet; the load effect applies
    // `initialRequest.current` when they do.
    if (!toc) return;
    const request = settleRequest(requested, pagesOf(toc));
    const effectiveToc = settleToc(tocWithRequestedPage(toc, request));
    const target = requestedPage(pagesOf(effectiveToc), request);
    // Only a page this table of contents can resolve counts as mirrored. An
    // earlier incomplete TOC must not swallow the route: when newer contents
    // arrive, this effect runs again and can still apply the page.
    if (!target) return;
    mirroredRouteRef.current = { bookId, pageId: requested };
    if (target.id === activePageIdRef.current) return;
    if (effectiveToc !== toc) {
      // The address bar named a page beyond the reading list; extending the
      // contents mirrors that external state into local state.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setToc(effectiveToc);
    }
    activePageIdRef.current = target.id;
    // The address bar is an external source of truth (back/forward); mirroring
    // its page into local state is exactly what this effect exists for.
    setActivePageId(target.id);
    if (book?.originalPdfUrl) {
      const locator =
        pagesOf(effectiveToc).findIndex((page) => page.id === target.id) + 1;
      if (locator > 0) requestPdfPage(locator);
    }
    if (layoutRef.current === "scroll") requestScroll(target.id);
  }, [
    book,
    bookId,
    initialPageId,
    requestPdfPage,
    requestScroll,
    settleRequest,
    settleToc,
    toc,
  ]);

  useLayoutEffect(() => {
    // The initial render matches the server; hydrate the remembered choices
    // once this commit is client-side, before the browser paints. A book or
    // account switch brings its own remembered choices, so the same read runs
    // when that identity changes.
    /* eslint-disable react-hooks/set-state-in-effect */
    setMode(modeStore.load(userId, bookId));
    setLayout(layoutStore.load(userId, bookId));
    setFontSize(fontSizeStore.load(userId));
    /* eslint-enable react-hooks/set-state-in-effect */
  }, [bookId, fontSizeStore, layoutStore, modeStore, userId]);

  useEffect(() => {
    // Zoom is not remembered per book: each opening starts fit-to-width.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setOriginalZoom(ORIGINAL_ZOOM_FIT);
    originalZoomRef.current = ORIGINAL_ZOOM_FIT;
    zoomAnchorRef.current = null;
  }, [bookId]);

  useLayoutEffect(() => {
    originalZoomRef.current = originalZoom;
  }, [originalZoom]);

  useLayoutEffect(() => {
    fontSizeRef.current = fontSize;
  }, [fontSize]);

  useLayoutEffect(() => {
    // Zooming changes every page image's size. Put the anchored content back
    // under the pointer; toolbar zooms fall back to the same relative scroll
    // offset, which keeps the current page in the viewport.
    const anchor = zoomAnchorRef.current;
    if (anchor === null) return;
    zoomAnchorRef.current = null;
    const element = scrollRef.current;
    if (!element) return;

    if (anchor.kind === "pointer" && anchor.width > 0 && anchor.height > 0) {
      const scaleX = element.scrollWidth / anchor.width;
      const scaleY = element.scrollHeight / anchor.height;
      const left = (anchor.left + anchor.x) * scaleX - anchor.x;
      const top = (anchor.top + anchor.y) * scaleY - anchor.y;
      if (typeof element.scrollTo === "function") {
        element.scrollTo({ left: Math.max(0, left), top: Math.max(0, top) });
      } else {
        element.scrollLeft = Math.max(0, left);
        element.scrollTop = Math.max(0, top);
      }
      return;
    }

    const range = element.scrollHeight - element.clientHeight;
    const ratio =
      anchor.kind === "ratio"
        ? anchor.ratio
        : anchor.height > 0
          ? (anchor.top + anchor.y) / anchor.height
          : 0;
    element.scrollTop = range > 0 ? Math.round(ratio * range) : 0;
  }, [originalZoom]);

  useEffect(() => {
    if (!tocOpen) return;
    // `toc` is a dependency because a late catalog replaces the page buttons
    // with chapter buttons: the current chapter is the item to center then.
    //
    // Scroll the drawer itself, not every scrollable ancestor:
    // `scrollIntoView` would also move `overflow: hidden` shell boxes and the
    // document, which lifts the reader's own header off screen. Centering is
    // the item's midpoint against the drawer's scrollport.
    // Prefer the section row when one contains the page; the chapter row is
    // the fallback for front matter outside every chapter range.
    const item = currentTocSectionRef.current ?? currentTocItemRef.current;
    const list = item?.closest<HTMLElement>("[data-reader-toc]");
    if (!item || !list) return;
    const itemRect = item.getBoundingClientRect();
    const listRect = list.getBoundingClientRect();
    const top =
      list.scrollTop +
      itemRect.top -
      listRect.top -
      list.clientTop -
      (list.clientHeight - itemRect.height) / 2;
    if (typeof list.scrollTo === "function") {
      list.scrollTo({ top: Math.max(0, top) });
    } else {
      list.scrollTop = Math.max(0, top);
    }
  }, [activePageId, chapterToggles, toc, tocOpen]);

  // Text runs longer or shorter than the printed page, and the images of one
  // book can differ in shape, so both columns move while their pages arrive.
  const readingAnchor = useReadingAnchor({
    rootRef: scrollRef,
    enabled:
      layout === "scroll" &&
      !loadingBook &&
      !error &&
      !pdfSwapped,
    revision: useMemo(() => [entries, mode], [entries, mode]),
  });

  // Scroll requests run after the slots for the target page are in the DOM,
  // including when a book first loads or the layout switches back to scroll.
  useLayoutEffect(() => {
    if (scrollNonce === 0 || layout !== "scroll") return;
    const target = scrollTargetRef.current;
    if (!target) return;
    const scroller = scrollRef.current;
    if (!scroller) return;
    const element = findPageElement(scroller, target.pageId);
    if (!element) return;
    // Consume the request only once its slot exists; the book may still be
    // switching from the loading state to the page column.
    scrollTargetRef.current = null;
    // Align the page with the reading scrollport's top. Calling
    // `scrollIntoView` here instead would walk every ancestor — including the
    // hidden-overflow app shell and the document — and shift the whole reader,
    // header included, up by the same offset.
    const pageRect = element.getBoundingClientRect();
    const scrollerRect = scroller.getBoundingClientRect();
    const top =
      scroller.scrollTop +
      pageRect.top +
      target.into * pageRect.height -
      scrollerRect.top -
      scroller.clientTop;
    if (typeof scroller.scrollTo === "function") {
      scroller.scrollTo({ top: Math.max(0, top) });
    } else {
      scroller.scrollTop = Math.max(0, top);
    }
    readingAnchor.hold(target.pageId, target.into);
  }, [layout, loadingBook, readingAnchor, scrollNonce, toc]);

  useEffect(() => {
    // While the page images are on top they load exactly as they always did.
    // After the handoff the PDF view fetches its own pages through PDF.js.
    if (activePageId && !pdfSwapped) loadPage(activePageId);
  }, [activePageId, loadPage, pdfSwapped]);

  // The catalogue's "Read" entry returns here next time. Only a loaded book
  // has a reliable page list, so nothing is written while the table of
  // contents is still on its way.
  useEffect(() => {
    // Right after a switch, `toc` and the page still belong to the previous book.
    if (toc?.bookId !== bookId || !activePageId) return;
    positionStore.save(userId, bookId, activePageId);
  }, [activePageId, bookId, positionStore, toc, userId]);

  // Paged mode shows one page, so each turn starts at its top.
  useEffect(() => {
    // The PDF column owns its own scroll position, and `goTo` already sent it
    // the target page; scrolling it back to the top would undo that jump.
    if (layout === "paged" && !pdfSwapped) scrollToTop();
  }, [activePageId, layout, pdfSwapped, scrollToTop]);

  const pages = useMemo(() => pagesOf(toc), [toc]);
  // Read by the PDF's visible-page callback, which must keep one identity
  // across the late catalog upgrade so that callback is not re-fired just
  // because the page list arrived.
  const pdfPagesRef = useRef(pages);
  useLayoutEffect(() => {
    pdfPagesRef.current = pages;
  }, [pages]);

  // Keep the background PDF on the page the page-image column is showing.
  // Scrolling and paging during the page-image phase must not let the PDF
  // surface hand over at a page the learner already left.
  useEffect(() => {
    if (!pdfOnImages || !activePageId) return;
    // The PDF may take over between a commit and this effect; asking again
    // would then move it from the learner's place to the top of the page.
    if (pdfArrivedRef.current) return;
    const locator = pages.findIndex((page) => page.id === activePageId) + 1;
    if (locator > 0) requestPdfPage(locator);
  }, [activePageId, pages, pdfOnImages, requestPdfPage]);

  const pageIds = useMemo(() => pages.map((page) => page.id), [pages]);
  // Saved pictures are named after the book the reader is showing.
  const exportBase = book?.title?.trim() || bookId;
  // The lightbox only knows about pages that have finished loading: their
  // page scan or inline figures are the pictures the reader can actually see.
  const galleryImages = useMemo(
    () =>
      ReaderImageGallery.collect(pages, (pageId) => {
        const entry = entries.get(pageId);
        const page = entry?.status === "ready" ? entry.page : null;
        return {
          page,
          pageImage: page
            ? mode === "original" || page.quality !== "ok" || page.blocks.length === 0
            : false,
        };
      }),
    [entries, mode, pages],
  );
  const viewerImage = viewer
    ? galleryImages.find((image) => image.key === viewer.key) ?? null
    : null;
  const citedPage = useMemo(() => {
    const requested = citedPageId?.trim();
    if (!requested) return null;
    return pages.find((page) => page.id === requested) ?? null;
  }, [citedPageId, pages]);
  const currentIndex = pages.findIndex((page) => page.id === activePageId);
  // Catalog pages are the reader's own 1..N page numbers, so the reading
  // position is also the number the drawer's chapter lookup needs.
  const currentPageNumber = currentIndex >= 0 ? currentIndex + 1 : null;
  const currentCatalogChapter = ReaderBookCatalog.currentChapter(
    toc?.catalog,
    currentPageNumber,
  );
  // A section is known by its opening page only. The last section that opened
  // at or before the current page is the one whose range contains it.
  const currentCatalogSection = useMemo<ReaderCatalogSection | null>(() => {
    if (!currentCatalogChapter || currentPageNumber === null) return null;
    let current: ReaderCatalogSection | null = null;
    for (const section of currentCatalogChapter.sections) {
      if (section.page !== null && section.page <= currentPageNumber) {
        current = section;
      }
    }
    return current;
  }, [currentCatalogChapter, currentPageNumber]);
  // Chapters list only their titles until the learner opens them. The current
  // chapter opens by itself so its `aria-current` section never hides; an
  // untitled group is the flat, section-only catalog and has nothing to fold.
  const chapterExpanded = useCallback(
    (chapter: ReaderCatalogChapter) =>
      !chapter.title ||
      chapter.sections.length === 0 ||
      (chapterToggles[chapter.id] ??
        chapter.id === currentCatalogChapter?.id),
    [chapterToggles, currentCatalogChapter],
  );
  const toggleChapter = useCallback(
    (chapter: ReaderCatalogChapter) => {
      setChapterToggles((previous) => ({
        ...previous,
        [chapter.id]: !(previous[chapter.id] ?? chapterExpanded(chapter)),
      }));
    },
    [chapterExpanded],
  );
  const previous = currentIndex > 0 ? pages[currentIndex - 1] : null;
  const next =
    currentIndex >= 0 && currentIndex < pages.length - 1 ? pages[currentIndex + 1] : null;

  const activate = useCallback(
    (pageId: string, emit: boolean) => {
      if (activePageIdRef.current === pageId) return;
      activePageIdRef.current = pageId;
      setActivePageId(pageId);
      if (emit) onPageChange?.(pageId);
    },
    [onPageChange],
  );
  const activateRef = useRef(activate);
  useLayoutEffect(() => {
    activateRef.current = activate;
  }, [activate]);

  /**
   * The PDF view's visible page drives the same position model as the page
   * column: the counter, the saved position, the TOC highlight and the URL all
   * follow this one page id.
   */
  const handlePdfVisibleLocator = useCallback(
    (locator: number) => {
      const pending = pdfPendingLocatorRef.current;
      if (pending !== null) {
        // A jump in flight starts at page 1 in the PDF column even when the
        // citation names page 40. Only a report at the target ends that jump;
        // a neighbouring measurement is still the old position, not a page
        // turn, and must not undo the navigation.
        if (locator !== pending) return;
        pdfPendingLocatorRef.current = null;
      }
      pdfVisibleLocatorRef.current = locator;
      if (pdfArrivedRef.current) return;
      const targetId = pdfPagesRef.current[locator - 1]?.id;
      if (targetId) activateRef.current(targetId, true);
    },
    [],
  );

  // A jump can finish without producing a visible-page report: its target is
  // often the page already on screen. It can also give up (the clamped target
  // never appears). Either way the attempt is over, and leaving the pending
  // flag set would discard every later report — page counter, URL, contents
  // highlight and saved position would all freeze. The pending check in
  // `handlePdfVisibleLocator` still suppresses stale reports made *during* the
  // jump; by the time this runs the scroller is already at the target.
  const handlePdfJumpHandled = useCallback(
    (locator: number, landed: boolean) => {
      if (landed) pdfLandedLocatorRef.current = locator;
      pdfPendingLocatorRef.current = null;
    },
    [],
  );

  /**
   * Let PDF.js settle a page list the catalogue got wrong. The original view
   * renders the document's real pages, so the reader's own numbering must end
   * where the PDF ends: a short list loses its last pages, an overstated one
   * keeps the header and pager pointing at pages that do not exist.
   */
  const handlePdfPageCount = useCallback(
    (count: number) => {
      pdfPageCountRef.current = { bookId, count };
      setPdfCountedBookId(bookId);
      setToc((previous) => {
        if (!previous || previous.bookId !== bookId) return previous;
        return tocWithPageCount(previous, count);
      });
      // The catalogue may have promised pages this document does not contain.
      // Move a position past the real last page back onto it now, before the
      // jump lands, so the handoff can still recognise the page as current.
      // Use the last page still in the list rather than `String(count)`:
      // titled catalogues may not identify their pages by ordinal, and an id
      // that does not exist would leave the counter on a phantom page.
      const known = pdfPagesRef.current;
      const lastRetained = known[Math.min(count, known.length) - 1];
      const current = activePageIdRef.current;
      const currentIndex = current
        ? known.findIndex((page) => page.id === current)
        : -1;
      if (lastRetained && currentIndex >= count) {
        activateRef.current(lastRetained.id, true);
      }
    },
    [bookId],
  );

  /**
   * Hand the column over only when the page the reader is looking at has
   * actually painted. A page-one paint that arrives while a citation jump is
   * still travelling is not enough.
   */
  const handlePdfPagePainted = useCallback(
    (locator: number) => {
      if (pdfSwappedBookId === bookId) return;
      if (pdfLandedLocatorRef.current !== locator) return;
      const pageId = pdfPagesRef.current[locator - 1]?.id;
      if (!pageId || pageId !== activePageIdRef.current) return;
      // Carry the learner's position inside the page, not just the page
      // number: the PDF surface is already scrolled to the page top, so shift
      // it by however far the page-image column had scrolled into that page.
      const imageScroller = scrollRef.current;
      const pdfScroller = pdfViewportRef.current;
      const imagePage = findPageElement(imageScroller, pageId);
      const pdfPage = pdfScroller?.querySelector<HTMLElement>(
        `[data-reader-unit="${locator}"]`,
      );
      if (imageScroller && pdfScroller && imagePage && pdfPage) {
        const imageRect = imagePage.getBoundingClientRect();
        if (imageRect.height > 0) {
          const imageRoot = imageScroller.getBoundingClientRect();
          // A cited page carries a small header above its scan. The PDF page
          // has no such header, so measure the visible scan, not the slot,
          // or the handoff pushes the PDF content up by the header's height.
          const imageHead = imagePage.querySelector<HTMLElement>(
            ".tm-reader-original-head",
          );
          const imageTop =
            imageRect.top + (imageHead?.getBoundingClientRect().height ?? 0);
          // Keep the fraction unclamped. At the top of the document the slot
          // sits below the column's header inset, so a negative fraction is
          // the honest offset; clamping it to zero would scroll the PDF down
          // by that inset and hide the first lines under the floating header.
          const fraction = (imageRoot.top - imageTop) / imageRect.height;
          const pdfRect = pdfPage.getBoundingClientRect();
          if (pdfRect.height > 0) {
            const pdfRoot = pdfScroller.getBoundingClientRect();
            const current = (pdfRoot.top - pdfRect.top) / pdfRect.height;
            // The browser clamps a scroll origin at zero; assign it explicitly
            // so environments without layout do not retain a negative offset.
            pdfScroller.scrollTop = Math.max(
              0,
              pdfScroller.scrollTop +
                (fraction - current) * pdfRect.height,
            );
          }
        }
      }
      // The page-image scroller is focusable so scroll-mode arrows and
      // PageDown reach it. Once it unmounts that focus would fall back to the
      // document body and the PDF column would not receive those keys, so
      // remember to hand focus over with the scroll element.
      const focused = document.activeElement;
      pdfFocusCarryRef.current = Boolean(
        imageScroller &&
          focused &&
          (focused === imageScroller || imageScroller.contains(focused)),
      );
      if (!pdfOnly) pdfArrivedRef.current = true;
      setPdfSwappedBookId(bookId);
    },
    [bookId, pdfOnly, pdfSwappedBookId],
  );

  const handlePdfPagePaintFailed = useCallback((locator: number) => {
    setUnpaintable((known) => (known.has(locator) ? known : new Set(known).add(locator)));
  }, []);

  const handlePageImage = useCallback((pageId: string, outcome: "shown" | "failed") => {
    setPageImages((known) => new Map(known).set(pageId, outcome));
  }, []);

  /** Open the PDF of a file once more, below the page images on screen. */
  const retryPdf = useCallback(() => {
    setPdfLateBookId(null);
    setUnpaintable(NO_PAGES);
    setPdfFailedBookId(null);
  }, []);

  useLayoutEffect(() => {
    if (!pdfSwapped || !pdfFocusCarryRef.current) return;
    pdfFocusCarryRef.current = false;
    scrollRef.current?.focus({ preventScroll: true });
  }, [pdfSwapped]);

  useEffect(() => {
    const surface = pdfSwapped ? scrollRef.current : null;
    if (!surface || !pdfArrivedRef.current) return;
    const look = () => ({
      top: surface.scrollTop,
      layout: `${surface.clientWidth} ${surface.clientHeight} ${surface.scrollHeight}`,
    });
    let seen = look();
    const relaidOut = () => {
      seen = look();
    };
    const onScroll = () => {
      if (!pdfArrivedRef.current) return;
      const now = look();
      if (now.layout !== seen.layout) {
        // Zooming, resizing and pages getting their real height scroll too, to
        // keep the place; the learner turned no page.
        seen = now;
        return;
      }
      if (Math.abs(now.top - seen.top) <= 2) return;
      pdfArrivedRef.current = false;
      // The PDF only reports a page that differs from the one it named last.
      const locator = pdfVisibleLocatorRef.current;
      if (locator !== null) handlePdfVisibleLocator(locator);
    };
    // The browser may lay the new sizes out before it reports the scrolling.
    const observer =
      typeof ResizeObserver === "undefined" ? null : new ResizeObserver(relaidOut);
    observer?.observe(surface);
    if (surface.firstElementChild) observer?.observe(surface.firstElementChild);
    surface.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      observer?.disconnect();
      surface.removeEventListener("scroll", onScroll);
    };
  }, [handlePdfVisibleLocator, pdfSwapped]);

  // A PDF that never becomes ready stops loading on its own. Staying on the
  // page images is the fallback; there is deliberately no error toast. A file
  // keeps loading: its page count and its text come from the PDF alone.
  useEffect(() => {
    if (!pdfMounted || pdfSwapped) return;
    const timer = window.setTimeout(() => {
      if (presentsFiles) {
        setPdfLateBookId(bookId);
        return;
      }
      console.warn(
        `[reader] The PDF was not ready after ${PDF_BACKGROUND_TIMEOUT_MS / 1000} s; keeping the page images`,
      );
      pdfPendingLocatorRef.current = null;
      setPdfJump(null);
      setPdfFailedBookId(bookId);
    }, PDF_BACKGROUND_TIMEOUT_MS);
    return () => window.clearTimeout(timer);
  }, [bookId, pdfMounted, pdfSwapped, presentsFiles]);

  useScrollPageTracker({
    rootRef: scrollRef,
    pageIds,
    // The PDF column reports its own visible page; this tracker only knows
    // the page-image slots.
    enabled: layout === "scroll" && !loadingBook && !error && !pdfSwapped,
    onActivePageChange: (pageId) => activate(pageId, true),
    // Ctrl/meta+wheel and the zoom keys rescale the whole column. The slot at
    // the top edge can change without the learner scrolling, so that
    // measurement is not a page turn; the next real scroll reports again.
    // A held jump already named its page.
    shouldReport: () =>
      Date.now() - zoomGestureAtRef.current > ZOOM_GESTURE_SETTLE_MS &&
      !readingAnchor.holding(),
    beforeMeasure: readingAnchor.settle,
  });

  const goTo = useCallback(
    (target: ReaderPageRef | null) => {
      if (!target) return;
      const locator = pages.findIndex((page) => page.id === target.id) + 1;
      activate(target.id, true);
      hideHeader();
      if (pdfBook) {
        // Citation, TOC and pager all name the same 1-based PDF page. While
        // the page images are still on top they also need to follow, so the
        // handoff leaves the learner on the page they navigated to.
        if (locator > 0) requestPdfPage(locator);
        if (!pdfSwapped) {
          if (layout === "scroll") requestScroll(target.id);
          else {
            suppressRevealAtTopRef.current = true;
            scrollToTop();
          }
        }
      } else if (layout === "scroll") requestScroll(target.id);
      else {
        suppressRevealAtTopRef.current = true;
        scrollToTop();
      }
    },
    [
      activate,
      hideHeader,
      layout,
      pages,
      pdfBook,
      pdfSwapped,
      requestPdfPage,
      requestScroll,
      scrollToTop,
    ],
  );

  const goBy = useCallback(
    (direction: -1 | 1) => {
      if (currentIndex < 0) return;
      goTo(pages[currentIndex + direction] ?? null);
    },
    [currentIndex, goTo, pages],
  );

  /** Open one catalog entry at the page its range starts on. */
  const openCatalogEntry = useCallback(
    (page: number | null) => {
      if (page !== null) goTo(pageRef(page));
      if (isMobile) setTocOpen(false);
    },
    [goTo, isMobile],
  );

  // The document listener is stable; this ref gives it the latest page list
  // before the browser paints the newly loaded table of contents.
  const navigateByRef = useRef(goBy);
  useLayoutEffect(() => {
    navigateByRef.current = goBy;
  }, [goBy]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (
        event.defaultPrevented ||
        event.metaKey ||
        event.ctrlKey ||
        event.altKey ||
        event.shiftKey
      ) {
        return;
      }
      const target = event.target;
      if (
        target instanceof HTMLElement &&
        target.closest("input, textarea, select, [contenteditable='true'], [role='menu']")
      ) {
        return;
      }
      if (event.key === "Escape") {
        if (isMobile || compact) setTocOpen(false);
        return;
      }
      // Scroll mode leaves arrows and PageUp/PageDown to the browser.
      if (layoutRef.current !== "paged") return;
      if (event.key === "ArrowLeft" || event.key === "PageUp") {
        event.preventDefault();
        navigateByRef.current(-1);
      } else if (event.key === "ArrowRight" || event.key === "PageDown") {
        event.preventDefault();
        navigateByRef.current(1);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [compact, isMobile]);

  /** The page being read and how much of it lies above the top edge of the column. */
  const placeAtEdge = (): { pageId: string; into: number } | null => {
    const scroller = scrollRef.current;
    let pageId = activePageIdRef.current;
    if (!scroller || !pageId) return null;
    const edge = scroller.getBoundingClientRect().top;
    let page = findPageElement(scroller, pageId);
    if (pdfSwapped) {
      const units = Array.from(
        scroller.querySelectorAll<HTMLElement>("[data-reader-unit]"),
      );
      const current = pages.findIndex((item) => item.id === pageId);
      // The PDF counts the page that covers most of the view, which can be the
      // one after the page at the top edge. A page just taken over is still
      // the right one, wherever the PDF could put it. After a jump the gap
      // above the page is at the edge, or the last pixels of the page before.
      const index = pdfArrivedRef.current
        ? current
        : units.findIndex(
            (unit) => unit.getBoundingClientRect().bottom > edge + PDF_PAGE_GAP,
          );
      page = units[index] ?? null;
      pageId = pages[index]?.id ?? pageId;
    }
    const rect = page?.getBoundingClientRect();
    if (!rect || rect.height <= 0) return { pageId, into: 0 };
    const share = (edge - rect.top) / rect.height;
    return { pageId, into: share > 0 && share < 1 ? share : 0 };
  };

  /**
   * Show the book in the other view, at the page being read.
   *
   * The pages of the two views differ in height, and most of them only get their
   * final height while they load. The page is held until the learner moves, so
   * none of that counts as turning pages in the counter, the address or the
   * saved position.
   */
  const showMode = (nextMode: ReaderViewMode) => {
    const place = layout === "scroll" ? placeAtEdge() : null;
    if (place && pdfSwapped) {
      // The other column counts the page at its top edge.
      activate(place.pageId, true);
      // It is mounted anew, at its top.
      requestScroll(place.pageId, place.into);
    } else if (place) {
      // The column stays mounted; hold on before its pages change.
      readingAnchor.hold(place.pageId, place.into);
    }
    const pageId = activePageIdRef.current;
    setMode(nextMode);
    modeStore.save(userId, bookId, nextMode);
    // Entering the original view always starts on the page images again; the
    // PDF is mounted fresh (when this view mounts it) and hands over when it
    // has the current page.
    setPdfSwappedBookId(null);
    if (nextMode === "original") {
      // A retry is the learner asking the PDF view to try again, and the
      // original view should open at the page they were reading.
      setPdfFailedBookId(null);
      const locator = pages.findIndex((page) => page.id === pageId) + 1;
      if (locator > 0) requestPdfPage(locator);
    }
  };

  const showLayout = (nextLayout: ReaderLayoutMode) => {
    setLayout(nextLayout);
    layoutStore.save(userId, bookId, nextLayout);
    // The PDF column is continuous in both layouts; let it keep its place.
    if (pdfSwapped) return;
    const pageId = activePageIdRef.current;
    if (nextLayout === "paged") scrollToTop();
    else if (pageId) requestScroll(pageId);
  };

  // "Undo" is pressed seconds later, when the page or the PDF's state may be another.
  const showRef = useRef({ mode: showMode, layout: showLayout });
  useLayoutEffect(() => {
    showRef.current = { mode: showMode, layout: showLayout };
  });

  const toggleMode = () => {
    showMode(mode === "reflow" ? "original" : "reflow");
    showHeader();
    showToast(t("Reading view changed"), () => showRef.current.mode(mode));
  };

  const toggleLayout = () => {
    showLayout(layout === "scroll" ? "paged" : "scroll");
    showHeader();
    showToast(t("Page layout changed"), () => showRef.current.layout(layout));
  };

  const toggleToc = () => {
    showHeader();
    // Every visit starts from the reading position: the current chapter opens
    // and the other chapters collapse, even if the learner folded them last
    // time.
    if (!tocOpen) setChapterToggles({});
    setTocOpen((open) => !open);
  };

  const captureZoomAnchor = useCallback(
    (point?: { clientX: number; clientY: number }) => {
      const element = scrollRef.current;
      if (!element) {
        zoomAnchorRef.current = { kind: "ratio", ratio: 0 };
        return;
      }
      const range = element.scrollHeight - element.clientHeight;
      const ratio = range > 0 ? element.scrollTop / range : 0;
      if (!point) {
        zoomAnchorRef.current = { kind: "ratio", ratio };
        return;
      }
      const rect = element.getBoundingClientRect();
      zoomAnchorRef.current = {
        kind: "pointer",
        x: point.clientX - rect.left,
        y: point.clientY - rect.top,
        left: element.scrollLeft,
        top: element.scrollTop,
        width: element.scrollWidth,
        height: element.scrollHeight,
      };
    },
    [],
  );

  const setZoom = useCallback(
    (next: number, point?: { clientX: number; clientY: number }) => {
      const clamped = Math.min(
        ORIGINAL_ZOOM_MAX,
        Math.max(ORIGINAL_ZOOM_MIN, next),
      );
      // At either limit the page does not change size, so there is nothing to
      // re-anchor and no render worth scheduling.
      if (clamped === originalZoomRef.current) return;
      zoomGestureAtRef.current = Date.now();
      captureZoomAnchor(point);
      originalZoomRef.current = clamped;
      setOriginalZoom(clamped);
    },
    [captureZoomAnchor],
  );

  const stepZoom = useCallback(
    (direction: -1 | 1, point?: { clientX: number; clientY: number }) => {
      setZoom(originalZoomRef.current + direction * ORIGINAL_ZOOM_STEP, point);
    },
    [setZoom],
  );

  const applyFontSize = useCallback(
    (next: ReaderFontSize) => {
      if (next === fontSizeRef.current) return;
      zoomGestureAtRef.current = Date.now();
      fontSizeRef.current = next;
      setFontSize(next);
      fontSizeStore.save(userId, next);
    },
    [fontSizeStore, userId],
  );

  const stepFontSize = useCallback(
    (direction: -1 | 1) => {
      const currentIndex = READER_FONT_SIZES.indexOf(fontSizeRef.current);
      const next = READER_FONT_SIZES[currentIndex + direction];
      if (next === undefined) return;
      applyFontSize(next);
    },
    [applyFontSize],
  );

  const decreaseFontSize = useCallback(() => stepFontSize(-1), [stepFontSize]);
  const increaseFontSize = useCallback(() => stepFontSize(1), [stepFontSize]);

  // Ctrl/meta + wheel (and trackpad pinch) anywhere in the reader rescales
  // what the reader is showing: the original scan or the reflowed text size.
  // Binding it to the whole reader keeps the gesture from reaching the
  // browser, whose whole-app zoom is what used to reflow the column and turn
  // the page under the pointer.
  useCtrlWheelZoom({
    targetRef: rootRef,
    onStep: (direction, event) => {
      if (mode === "original") {
        // The same zoom state drives the page images and the PDF.js renderer,
        // so a gesture works before and after the handoff.
        stepZoom(direction, event);
      } else stepFontSize(direction);
    },
  });

  // The same gestures as Ctrl+= / Ctrl+- / Ctrl+0 stay scoped to the reader:
  // with focus elsewhere the browser's own page zoom keeps working.
  useCtrlZoomKeys({
    targetRef: rootRef,
    onZoomIn: () => {
      if (mode === "original") {
        stepZoom(1);
      } else stepFontSize(1);
    },
    onZoomOut: () => {
      if (mode === "original") {
        stepZoom(-1);
      } else stepFontSize(-1);
    },
    onReset: () => {
      if (mode === "original") {
        setZoom(ORIGINAL_ZOOM_FIT);
      } else applyFontSize(100);
    },
  });

  // Middle-button drag pans the column once zooming makes it wider or taller
  // than the viewport; on a page that fits, the middle click is left alone.
  useMiddleButtonPan({
    targetRef: scrollRef,
    // The zoomed PDF column overflows just like the zoomed page-image column;
    // the hook itself still ignores the gesture while the page fits.
    enabled: !loadingBook && !error,
    // The handoff replaces the scroll element under the same ref; rebind the
    // pan listeners to the PDF column.
    bindKey: pdfSwapped,
  });

  const openImage = useCallback((key: string, trigger: HTMLElement) => {
    showHeader();
    setViewer({ key, triggerKey: key, trigger });
  }, [showHeader]);

  /**
   * A PDF that cannot be opened falls back to the existing page-image view.
   * The failure is remembered per book so this render tree does not remount
   * the PDF view in a loop.
   */
  const handlePdfLoadError = useCallback(() => {
    pdfPendingLocatorRef.current = null;
    setPdfJump(null);
    setPdfSwappedBookId(null);
    setPdfFailedBookId(bookId);
  }, [bookId]);

  // The reader's PDF surface is presentation only: selection, annotations and
  // the copy/save image toolbar belong to the reflow view and its lightbox.
  const ignorePdfSelection = useCallback(() => undefined, []);

  const closeImage = useCallback(() => {
    setViewer((current) => {
      restoreFocusRef.current = current?.triggerKey ?? null;
      restoreTriggerRef.current = current?.trigger ?? null;
      return null;
    });
  }, []);

  useEffect(() => {
    // The page HTML may have been rebuilt while the lightbox was open, so the
    // element that opened it can be stale. Find the current trigger by key and
    // put focus back on the same picture after the close has painted.
    const key = restoreFocusRef.current;
    const previousTrigger = restoreTriggerRef.current;
    restoreFocusRef.current = null;
    restoreTriggerRef.current = null;
    if (!key) return;
    const trigger =
      previousTrigger?.isConnected === true
        ? previousTrigger
        : Array.from(
            document.querySelectorAll<HTMLElement>("[data-reader-image]"),
          ).find((element) => element.dataset.readerImage === key);
    trigger?.focus();
  }, [viewer]);

  const selectImage = useCallback((key: string) => {
    setViewer((current) => (current ? { ...current, key } : current));
  }, []);

  const selectPage = (target: ReaderPageRef) => {
    goTo(target);
    if (isMobile) setTocOpen(false);
  };

  const displayedPageNumber = currentIndex >= 0 ? currentIndex + 1 : 0;

  /**
   * The header pager is a typed page entry as well as a position indicator.
   * A whole number clamps to 1..page count and goes through `selectPage`, so
   * scroll and paged mode behave exactly like a click; anything that is not a
   * number drops the draft and leaves the reading position alone.
   */
  const commitPageDraft = () => {
    const value = (pageDraft ?? String(displayedPageNumber)).trim();
    const number = Number(value);
    if (!value || !Number.isFinite(number) || !Number.isInteger(number)) {
      setPageDraft(null);
      return;
    }
    if (pages.length === 0) {
      setPageDraft(null);
      return;
    }
    const target = Math.min(Math.max(number, 1), pages.length);
    setPageDraft(null);
    selectPage(pages[target - 1]);
  };

  // Until PDF.js has counted a file's pages, the list only reaches the page asked for.
  const pageTotal =
    presentsFiles && !toc?.complete && pdfCountedBookId !== bookId ? null : pages.length;
  const labelledPage = currentIndex >= 0 ? currentIndex + 1 : 0;
  const title = book?.title ?? dataSource.fileName?.(bookId) ?? "";
  const pageLabel =
    labelledPage === 0
      ? ""
      : pageTotal === null
        ? t("Page {{page}}", { page: labelledPage })
        : t("Page {{page}} of {{pages}}", { page: labelledPage, pages: pageTotal });
  const pdfPageOf = (locator: number) => {
    if (!presentsFiles || !pdfBook) return undefined;
    return pdfMounted && pdfLateBookId !== bookId && !unpaintable.has(locator)
      ? "awaited"
      : "failed";
  };
  const modeLabel =
    mode === "reflow"
      ? t("Current: reflowed. Click to switch to the original.")
      : t("Current: original. Click to switch to reflowed.");
  const layoutLabel =
    layout === "scroll"
      ? t("Current: scrolling. Click to switch to one page at a time.")
      : t("Current: one page at a time. Click to switch to scrolling.");
  const backToCitationVisible =
    Boolean(citedPage) && Boolean(activePageId) && activePageId !== citedPage?.id;
  // Original-mode zoom scales the reading column itself, not the page inside
  // it: the overflowing box must be the column, or the centred column keeps
  // its gutter while the page spills off one side. tm.css turns this into the
  // column's width and drops the fit cap. A PDF book uses this during the
  // page-image phase too; the PDF surface receives the same percentage.
  const pageZoomScale =
    mode === "original" && originalZoom !== ORIGINAL_ZOOM_FIT
      ? originalZoom / 100
      : null;
  const menuId = useId();
  const fitOptions: ReaderHeaderFitOptions = {
    mode,
    hasCitation: backToCitationVisible,
    hasOpen: Boolean(onOpenInLibrary),
    hasLibrary: Boolean(onViewInLibrary),
    file: presentsFiles ? { hasPages: pages.length > 1 } : undefined,
  };
  // Why there is no page to read. A failure to load is told here only for a
  // file; a book has page images to fall back on and its own message.
  const pdfLost = presentsFiles && pdfFailed;
  // The page being read decides, unless another one is there to be read.
  const keepsPageImages =
    Boolean(book?.hasPageImages) &&
    ((activePageId !== null && pageImages.get(activePageId) !== "failed") ||
      [...pageImages.values()].includes("shown"));
  const fileNotice =
    book?.unavailable ??
    (presentsFiles && (error || (pdfLost && !keepsPageImages)) ? "unreadable" : null);
  const pdfNotice = pdfLost && !fileNotice;
  const availableHeaderActions = fileNotice
    ? []
    : ReaderHeaderFit.available(fitOptions);
  // On desktop every action has a permanent home: the contents button sits in
  // the left zone and the rest sit in the right zone. Only the phone header
  // still has to decide what fits, and only that header keeps an overflow menu.
  const visibleHeaderActions = fileNotice
    ? []
    : ReaderHeaderFit.visible(headerWidth, fitOptions);
  const headerActions = isMobile ? visibleHeaderActions : availableHeaderActions;
  const leftHeaderActions = headerActions.filter((action) => action === "toc");
  // The zoom group leaves the row before the title loses its room. The
  // compact panel's Fit action belongs to that group, so it leaves with it.
  const showZoom = !fileNotice && ReaderHeaderFit.showsZoom(headerWidth);
  const centerHeaderActions: ReaderHeaderAction[] =
    compact && showZoom
      ? headerActions.filter((action) => action === "fit")
      : [];
  const rightHeaderActions = headerActions.filter(
    (action) => action !== "toc" && !centerHeaderActions.includes(action),
  );
  const hiddenHeaderActions = isMobile
    ? availableHeaderActions.filter((action) => !visibleHeaderActions.includes(action))
    : [];
  // At narrow widths the reflow text-size group leaves the row. Its two steps
  // move into the overflow menu, so font size stays reachable in the side
  // panel as well as on a phone. The steps scale reflowed text only; in
  // original mode the group is zoom, so menu steps would do nothing.
  const fontStepsInMenu = !fileNotice && !showZoom && mode === "reflow";
  const showMenuTrigger = hiddenHeaderActions.length > 0 || fontStepsInMenu;
  const closeMenu = (restoreFocus = true) => {
    setMenuOpen(false);
    if (restoreFocus) menuTriggerRef.current?.focus();
  };

  useEffect(() => {
    // The menu belongs to the trigger that is on screen; widening the panel
    // must not leave it queued to reopen after the next resize.
    if (!showMenuTrigger) setMenuOpen(false);
  }, [showMenuTrigger]);

  const headerActionDefinitions: Record<
    ReaderHeaderAction,
    {
      label: string;
      ariaLabel: string;
      icon: ReactNode;
      onSelect: () => void;
      pressed?: boolean;
      expanded?: boolean;
    }
  > = {
    citation: {
      label: t("Back to cited page"),
      ariaLabel: t("Back to cited page"),
      icon: <CornerUpLeft size={16} strokeWidth={1.8} aria-hidden />,
      onSelect: () => {
        if (citedPage) goTo(citedPage);
      },
    },
    mode: {
      label:
        mode === "reflow" ? t("Show original page") : t("Show reflowed text"),
      ariaLabel: modeLabel,
      icon:
        mode === "reflow" ? (
          <Rows3 size={17} strokeWidth={1.7} aria-hidden />
        ) : (
          <ImageIcon size={17} strokeWidth={1.7} aria-hidden />
        ),
      onSelect: toggleMode,
      pressed: mode === "original",
    },
    toc: {
      label: t("Table of contents"),
      ariaLabel: t("Table of contents"),
      icon: <ListTree size={17} strokeWidth={1.7} aria-hidden />,
      onSelect: toggleToc,
      expanded: tocOpen,
    },
    fit: {
      label: t("Fit width"),
      ariaLabel: t("Fit width"),
      icon: <Scaling size={17} strokeWidth={1.7} aria-hidden />,
      onSelect: () => setZoom(ORIGINAL_ZOOM_FIT),
      pressed: originalZoom === ORIGINAL_ZOOM_FIT,
    },
    layout: {
      label:
        layout === "scroll"
          ? t("Show one page at a time")
          : t("Scroll continuously"),
      ariaLabel: layoutLabel,
      icon:
        layout === "scroll" ? (
          <ScrollText size={17} strokeWidth={1.7} aria-hidden />
        ) : (
          <FileText size={17} strokeWidth={1.7} aria-hidden />
        ),
      onSelect: toggleLayout,
      pressed: layout === "paged",
    },
    open: {
      label: t("Full screen"),
      ariaLabel: t("Full screen"),
      icon: <ExternalLink size={17} strokeWidth={1.7} aria-hidden />,
      onSelect: () => onOpenInLibrary?.(activePageId ?? ""),
    },
    library: {
      label: t("View in knowledge base"),
      ariaLabel: t("View in knowledge base"),
      icon: <BookOpen size={17} strokeWidth={1.7} aria-hidden />,
      onSelect: () => onViewInLibrary?.(),
    },
  };

  // Only actions the header had to hide belong in its menu; putting a visible
  // toolbar button in there too would duplicate it.
  const menuItems: ReaderHeaderMenuItem[] = hiddenHeaderActions.map((action) => {
    const definition = headerActionDefinitions[action];
    return {
      id: action,
      label: definition.label,
      icon: definition.icon,
      onSelect: definition.onSelect,
      checked: definition.pressed,
    };
  });
  if (fontStepsInMenu) {
    menuItems.push(
      // The menu item's callback runs on click, never during render; the ref
      // inside the font-size step keeps rapid clicks from using a stale size.
      // eslint-disable-next-line react-hooks/refs
      {
        id: "font-decrease",
        label: t("Decrease text size"),
        icon: <Minus size={16} strokeWidth={2} aria-hidden />,
        onSelect: decreaseFontSize,
        disabled: fontSize === READER_FONT_SIZES[0],
      },
      // eslint-disable-next-line react-hooks/refs
      {
        id: "font-increase",
        label: t("Increase text size"),
        icon: <Plus size={16} strokeWidth={2} aria-hidden />,
        onSelect: increaseFontSize,
        disabled: fontSize === READER_FONT_SIZES[READER_FONT_SIZES.length - 1],
      },
    );
  }

  return (
    <div
      ref={rootRef}
      className="tm-reader relative flex h-full min-h-0 flex-col bg-[var(--background)] text-[var(--foreground)]"
      data-header-mode={autoHide ? "overlay" : "flow"}
      style={
        {
          "--reader-font-scale": String(fontSize / 100),
          "--reader-header-height": `${READER_HEADER_HEIGHT}px`,
        } as CSSProperties
      }
    >
      <header
        ref={headerRef}
        data-reader-header=""
        data-layout={isMobile ? "mobile" : "zones"}
        data-reader-fit={
          isMobile
            ? "mobile"
            : ReaderHeaderFit.centeredRow(headerWidth)
              ? "roomy"
              : "tight"
        }
        data-compact={compact ? "true" : undefined}
        data-hidden={autoHide && headerHidden ? "true" : "false"}
        onFocusCapture={showHeader}
        className="tm-reader-header"
      >
        <div
          data-reader-zone="left"
          className="tm-reader-header-zone tm-reader-header-left"
        >
          <button
            type="button"
            onClick={onBack}
            aria-label={isMobile ? t("Close reader") : t("Go back")}
            data-reader-close=""
            className="tm-reader-header-button shrink-0"
          >
            {isMobile ? (
              <X size={18} strokeWidth={1.7} aria-hidden />
            ) : (
              <ArrowLeft size={18} strokeWidth={1.7} aria-hidden />
            )}
          </button>
          {leftHeaderActions.map((action) => {
            const definition = headerActionDefinitions[action];
            return (
              <Tooltip key={action} label={definition.ariaLabel}>
                <button
                  type="button"
                  onClick={definition.onSelect}
                  aria-label={definition.ariaLabel}
                  aria-pressed={definition.pressed}
                  aria-expanded={definition.expanded}
                  data-reader-action={action}
                  className="tm-reader-header-button tm-reader-tool-button"
                >
                  {definition.icon}
                </button>
              </Tooltip>
            );
          })}
          <div
            data-reader-title=""
            className="tm-reader-title-block min-w-0 flex-1"
          >
            <h1
              title={title}
              aria-label={title || undefined}
              className="truncate text-[15px] font-semibold tracking-[-0.01em]"
            >
              {title}
            </h1>
          </div>
        </div>

        <div
          data-reader-zone="center"
          className="tm-reader-header-zone tm-reader-header-center"
        >
          <div
            role="group"
            hidden={Boolean(fileNotice)}
            className={`${fileNotice ? "" : "flex "}shrink-0 items-center gap-0.5`}
            aria-label={pageLabel || undefined}
            title={pageLabel}
            data-reader-page-label=""
          >
            <button
              type="button"
              onClick={() => goBy(-1)}
              aria-label={t("Previous page")}
              aria-disabled={!previous}
              className="tm-reader-header-button"
            >
              <ChevronLeft size={17} strokeWidth={1.7} aria-hidden />
            </button>
            <input
              type="text"
              inputMode="numeric"
              pattern="[0-9]*"
              autoComplete="off"
              spellCheck={false}
              disabled={pages.length === 0}
              value={pageDraft ?? (displayedPageNumber ? String(displayedPageNumber) : "")}
              aria-label={t("Page number")}
              data-reader-page-input=""
              onFocus={(event) => event.currentTarget.select()}
              onChange={(event) => setPageDraft(event.target.value)}
              onBlur={() => setPageDraft(null)}
              onKeyDown={(event) => {
                if (event.key === "Enter") {
                  event.preventDefault();
                  commitPageDraft();
                  event.currentTarget.select();
                } else if (event.key === "Escape") {
                  event.preventDefault();
                  setPageDraft(null);
                  event.currentTarget.blur();
                }
              }}
              className="w-10 min-w-0 rounded-md border border-transparent bg-transparent px-0.5 py-0.5 text-center text-[12px] tabular-nums text-[var(--foreground)] hover:border-[var(--border)] focus:border-[var(--border)] focus:bg-[var(--background)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--ring)] disabled:opacity-60"
            />
            {pageTotal === null ? null : (
              <span
                aria-hidden="true"
                data-reader-page-total=""
                className="pr-0.5 text-[12px] tabular-nums text-[var(--muted-foreground)]"
              >
                {` / ${pageTotal}`}
              </span>
            )}
            <span className="sr-only" aria-live="polite" aria-atomic="true">
              {pageLabel}
            </span>
            <button
              type="button"
              onClick={() => goBy(1)}
              aria-label={t("Next page")}
              aria-disabled={!next}
              className="tm-reader-header-button"
            >
              <ChevronRight size={17} strokeWidth={1.7} aria-hidden />
            </button>
          </div>
          {showZoom && mode === "original" ? (
            <div
              role="group"
              aria-label={t("Original page zoom")}
              data-reader-zoom-group=""
              className="tm-reader-zoom-group shrink-0"
            >
              <Tooltip label={t("Zoom out")}>
                <button
                  type="button"
                  onClick={() => setZoom(originalZoom - ORIGINAL_ZOOM_STEP)}
                  disabled={originalZoom <= ORIGINAL_ZOOM_MIN}
                  aria-label={t("Zoom out")}
                  className="tm-reader-header-button tm-reader-tool-button"
                >
                  <Minus size={15} strokeWidth={2} aria-hidden />
                </button>
              </Tooltip>
              <span
                aria-live="polite"
                className="tm-reader-zoom-value"
                data-reader-zoom-value
              >
                {originalZoom}%
              </span>
              <Tooltip label={t("Zoom in")}>
                <button
                  type="button"
                  onClick={() => setZoom(originalZoom + ORIGINAL_ZOOM_STEP)}
                  disabled={originalZoom >= ORIGINAL_ZOOM_MAX}
                  aria-label={t("Zoom in")}
                  className="tm-reader-header-button tm-reader-tool-button"
                >
                  <Plus size={15} strokeWidth={2} aria-hidden />
                </button>
              </Tooltip>
            </div>
          ) : showZoom ? (
            <div
              role="group"
              aria-label={t("Text size")}
              data-reader-zoom-group=""
              className="tm-reader-zoom-group shrink-0"
            >
              <Tooltip label={t("Decrease text size")}>
                <button
                  type="button"
                  onClick={() => stepFontSize(-1)}
                  disabled={fontSize === READER_FONT_SIZES[0]}
                  aria-label={t("Decrease text size")}
                  className="tm-reader-header-button tm-reader-tool-button tm-reader-font-step"
                >
                  {"A−"}
                </button>
              </Tooltip>
              <span
                aria-live="polite"
                className="tm-reader-zoom-value"
                data-reader-font-size
              >
                {fontSize}%
              </span>
              <Tooltip label={t("Increase text size")}>
                <button
                  type="button"
                  onClick={() => stepFontSize(1)}
                  disabled={fontSize === READER_FONT_SIZES[READER_FONT_SIZES.length - 1]}
                  aria-label={t("Increase text size")}
                  className="tm-reader-header-button tm-reader-tool-button tm-reader-font-step"
                >
                  {"A+"}
                </button>
              </Tooltip>
            </div>
          ) : null}
          {centerHeaderActions.map((action) => {
            const definition = headerActionDefinitions[action];
            return (
              <Tooltip key={action} label={definition.ariaLabel}>
                <button
                  type="button"
                  onClick={definition.onSelect}
                  aria-label={definition.ariaLabel}
                  aria-pressed={definition.pressed}
                  aria-expanded={definition.expanded}
                  data-reader-action={action}
                  className="tm-reader-header-button tm-reader-tool-button"
                >
                  {definition.icon}
                </button>
              </Tooltip>
            );
          })}
        </div>

        <div
          data-reader-zone="right"
          className="tm-reader-header-zone tm-reader-header-right"
        >
          {rightHeaderActions.map((action) => {
            const definition = headerActionDefinitions[action];
            return (
              <Tooltip key={action} label={definition.ariaLabel}>
                <button
                  type="button"
                  onClick={definition.onSelect}
                  aria-label={definition.ariaLabel}
                  aria-pressed={definition.pressed}
                  aria-expanded={definition.expanded}
                  data-reader-action={action}
                  className="tm-reader-header-button tm-reader-tool-button"
                >
                  {definition.icon}
                </button>
              </Tooltip>
            );
          })}
          {showMenuTrigger ? (
            <div className="relative">
              <button
                ref={menuTriggerRef}
                type="button"
                onClick={() => setMenuOpen((open) => !open)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    showHeader();
                    setMenuOpen(true);
                  } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                    event.preventDefault();
                    showHeader();
                    setMenuOpen(true);
                  }
                }}
                aria-label={t("More actions")}
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                aria-controls={menuId}
                data-reader-menu-trigger=""
                className="tm-reader-header-button"
              >
                <MoreHorizontal size={17} strokeWidth={1.7} aria-hidden />
              </button>
              {menuOpen ? (
                <ReaderHeaderMenu
                  id={menuId}
                  label={t("Reader options")}
                  items={menuItems}
                  triggerRef={menuTriggerRef}
                  onClose={closeMenu}
                />
              ) : null}
            </div>
          ) : null}
        </div>
      </header>

      <div className="relative flex min-h-0 flex-1">
        {tocOpen ? (
          <>
            <button
              type="button"
              aria-label={t("Close")}
              onClick={() => setTocOpen(false)}
              className={
                compact
                  ? "absolute inset-0 z-30 bg-[var(--overlay)]"
                  : "fixed inset-0 z-30 bg-[var(--overlay)] min-[641px]:hidden"
              }
            />
            <aside
              data-reader-toc
              style={{
                paddingTop: autoHide
                  ? "calc(var(--reader-header-height, 44px) + 1rem)"
                  : "1rem",
              }}
              className={
                compact
                  ? "absolute inset-y-0 left-0 z-40 w-72 overflow-y-auto border-r border-[var(--border)] bg-[var(--card)] px-3 py-4"
                  : "z-40 w-64 shrink-0 overflow-y-auto border-r border-[var(--border)] bg-[var(--card)] px-3 py-4 max-[640px]:fixed max-[640px]:inset-y-0 max-[640px]:left-0 max-[640px]:w-72"
              }
            >
              <nav aria-label={t("Table of contents")}>
                <h2 className="mb-2 px-2 text-[11px] font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                  {t("Contents")}
                </h2>
                {toc?.catalog ? (
                  <ol className="space-y-1" data-reader-toc-tree="">
                    {toc.catalog.chapters.map((chapter) => {
                      const expanded = chapterExpanded(chapter);
                      const foldable =
                        Boolean(chapter.title) && chapter.sections.length > 0;
                      const sectionListId = `${tocTreeId}-${chapter.id}`;
                      return (
                        <li key={chapter.id}>
                          {chapter.title ? (
                            <div className="flex items-start gap-0.5">
                              {foldable ? (
                                <button
                                  type="button"
                                  onClick={() => toggleChapter(chapter)}
                                  aria-expanded={expanded}
                                  aria-controls={sectionListId}
                                  aria-label={t(
                                    expanded
                                      ? "Hide sections for {{chapter}}"
                                      : "Show sections for {{chapter}}",
                                    { chapter: chapter.title },
                                  )}
                                  data-reader-toc-chapter-toggle=""
                                  className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--ring)]"
                                >
                                  <ChevronRight
                                    size={14}
                                    aria-hidden
                                    className={`transition-transform duration-150 motion-reduce:transition-none ${
                                      expanded ? "rotate-90" : ""
                                    }`}
                                  />
                                </button>
                              ) : (
                                <span
                                  aria-hidden
                                  className="mt-0.5 h-6 w-6 shrink-0"
                                />
                              )}
                              {chapter.startPage === null ? (
                                <span
                                  data-reader-toc-chapter=""
                                  className="min-w-0 flex-1 rounded-lg px-2 py-1.5 text-[12.5px] font-semibold leading-snug text-[var(--muted-foreground)]"
                                >
                                  {chapter.title}
                                </span>
                              ) : (
                                <button
                                  ref={
                                    chapter === currentCatalogChapter
                                      ? currentTocItemRef
                                      : undefined
                                  }
                                  type="button"
                                  onClick={() =>
                                    openCatalogEntry(chapter.startPage)
                                  }
                                  aria-current={
                                    chapter === currentCatalogChapter
                                      ? "location"
                                      : undefined
                                  }
                                  data-reader-toc-chapter=""
                                  className={`min-w-0 flex-1 rounded-lg px-2 py-1.5 text-left text-[12.5px] font-semibold leading-snug transition-colors hover:bg-[var(--muted)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--ring)] ${
                                    chapter === currentCatalogChapter
                                      ? "bg-[var(--muted)] text-[var(--foreground)]"
                                      : "text-[var(--muted-foreground)]"
                                  }`}
                                >
                                  {chapter.title}
                                </button>
                              )}
                            </div>
                          ) : null}
                          {chapter.sections.length > 0 && expanded ? (
                            <ol
                              id={foldable ? sectionListId : undefined}
                              className="space-y-0.5 pl-9"
                            >
                              {chapter.sections.map((section) => {
                                const navigable = section.page !== null;
                                const active =
                                  section === currentCatalogSection;
                                return (
                                  <li key={section.id}>
                                    {navigable ? (
                                      <button
                                        ref={
                                          active
                                            ? currentTocSectionRef
                                            : undefined
                                        }
                                        type="button"
                                        onClick={() =>
                                          openCatalogEntry(section.page)
                                        }
                                        aria-current={
                                          active ? "page" : undefined
                                        }
                                        data-reader-toc-section=""
                                        className={`w-full rounded-lg px-2 py-1.5 text-left text-[12.5px] leading-snug transition-colors hover:bg-[var(--muted)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--ring)] ${
                                          active
                                            ? "bg-[var(--muted)] font-medium text-[var(--foreground)]"
                                            : "text-[var(--muted-foreground)]"
                                        }`}
                                      >
                                        {section.title}
                                      </button>
                                    ) : (
                                      <span
                                        data-reader-toc-section=""
                                        className="block rounded-lg px-2 py-1.5 text-[12.5px] leading-snug text-[var(--muted-foreground)]"
                                      >
                                        {section.title}
                                      </span>
                                    )}
                                  </li>
                                );
                              })}
                            </ol>
                          ) : null}
                        </li>
                      );
                    })}
                    {toc.catalog.truncated ? (
                      <li
                        data-reader-toc-truncated=""
                        className="px-2 py-1.5 text-[12px] italic text-[var(--muted-foreground)]"
                      >
                        {t("Table of contents truncated")}
                      </li>
                    ) : null}
                  </ol>
                ) : catalogState === "loading" ? (
                  <div
                    role="status"
                    data-reader-toc-generating=""
                    className="flex items-center gap-2 px-2 py-1 text-[11.5px] leading-snug text-[var(--muted-foreground)]"
                  >
                    <Loader2
                      size={14}
                      className="shrink-0 animate-spin motion-reduce:animate-none"
                      aria-hidden
                    />
                    <span className="min-w-0">
                      {t("Generating the table of contents…")}
                    </span>
                  </div>
                ) : (
                  <div
                    data-reader-toc-empty=""
                    className="flex items-start gap-2 px-2 py-1 text-[11.5px] leading-snug text-[var(--muted-foreground)]"
                  >
                    <span className="min-w-0 flex-1">
                      {catalogState === "failed"
                        ? t("Couldn't load the table of contents.")
                        : t("This book has no table of contents.")}
                    </span>
                    {catalogState === "failed" ? (
                      <button
                        type="button"
                        onClick={() => {
                          setCatalogState("loading");
                          loadCatalogTree();
                        }}
                        data-reader-toc-catalog-retry=""
                        className="shrink-0 rounded-md border border-[var(--border)] px-2 py-1 text-[11.5px] leading-none hover:bg-[var(--muted)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--ring)]"
                      >
                        {t("Retry")}
                      </button>
                    ) : null}
                  </div>
                )}
              </nav>
            </aside>
          </>
        ) : null}

        <PageTapZones
          enabled={layout === "paged"}
          onPrevious={() => goBy(-1)}
          onNext={() => goBy(1)}
          onCenter={autoHide ? toggleHeader : undefined}
          className="relative min-h-0 min-w-0 flex-1"
        >
          {pdfMounted ? (
            <div
              className="absolute inset-0"
              // The page images above it are the readable surface until the
              // handoff; the loader must not be announced as a second book.
              aria-hidden={pdfSwapped ? undefined : true}
            >
              <PdfDocumentView
                key={bookId}
                url={book?.originalPdfUrl ?? undefined}
                unitCount={pages.length}
                annotations={[]}
                jump={pdfJump}
                onSelection={ignorePdfSelection}
                // Until the handoff the PDF is a background loader; its own
                // page-one position must not pull the reader backwards.
                onVisibleLocatorChange={
                  pdfSwapped ? handlePdfVisibleLocator : undefined
                }
                onPageCountChange={handlePdfPageCount}
                onJumpHandled={handlePdfJumpHandled}
                onPagePainted={handlePdfPagePainted}
                onPagePaintFailed={handlePdfPagePaintFailed}
                disableAutoFetch
                disableStream
                // Opening a large scan reads every page dictionary,
                // so 8 KB ranges (measured) beat PDF.js's 64 KB default.
                rangeChunkSize={READER_PDF_RANGE_CHUNK_SIZE}
                releaseJump
                // The page-image column owns the reading scroll element while
                // it is on top; the PDF takes it over at the handoff.
                scrollContainerRef={
                  pdfSwapped ? scrollRef : pdfViewportRef
                }
                // The PDF column replaces the page-image column at the
                // handoff and must keep its landmark and keyboard scrolling.
                scrollRole={pdfSwapped && book ? "region" : undefined}
                scrollTabIndex={pdfSwapped ? 0 : undefined}
                scrollAriaLabel={book?.title}
                // Match the page-image column exactly: same 48 rem cap,
                // same header inset, no extra side gutter. The handoff then
                // changes the renderer, not the page's size or position.
                className="tm-reader-pdf-surface"
                maxPageWidth={768}
                horizontalPadding={0}
                // One zoom state spans both renderers: the background PDF is
                // already drawn at the same size as the page images, so the
                // handoff keeps the page and its zoom.
                zoom={originalZoom}
                onLoadError={handlePdfLoadError}
              />
            </div>
          ) : null}
          {!pdfSwapped ? (
          <div
            ref={scrollRef}
            data-reader-scroll=""
            role={book ? "region" : undefined}
            tabIndex={0}
            aria-label={book?.title}
            className={`h-full overflow-x-auto overflow-y-auto [scrollbar-gutter:stable] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-[var(--ring)] ${
              pdfMounted
                ? "absolute inset-0 z-10 bg-[var(--background)]"
                : ""
            }`}
          >
            <div
              data-reader-column=""
              data-reader-zoom={
                pageZoomScale === null ? undefined : String(originalZoom)
              }
              style={
                pageZoomScale === null
                  ? undefined
                  : ({ "--reader-page-zoom": String(pageZoomScale) } as CSSProperties)
              }
              className="tm-reader-content mx-auto w-full max-w-3xl px-4 pb-8 sm:px-6 lg:pb-12"
            >
              {fileNotice ? (
                <div
                  role="alert"
                  data-reader-file-notice={fileNotice}
                  className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-5 text-sm"
                >
                  <p>
                    {fileNotice === "deleted"
                      ? presentsFiles
                        ? t("This file has been deleted.")
                        : t("This material has been deleted.")
                      : fileNotice === "deletedOrHidden"
                        ? t("This material has been deleted, or you do not have access to it.")
                        : fileNotice === "tooLarge"
                          ? t("This file is too large to preview here. Download it to view it.")
                          : t("This document could not be opened.")}
                  </p>
                  {fileNotice === "unreadable" || fileNotice === "tooLarge" ? (
                    <div className="mt-3">
                      <FileFailureActions
                        book={book}
                        onRetry={
                          fileNotice === "unreadable"
                            ? () => setReloadKey((key) => key + 1)
                            : undefined
                        }
                      />
                    </div>
                  ) : null}
                </div>
              ) : error ? (
                <div
                  role="alert"
                  className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-5 text-sm"
                >
                  <p>{t("guidedLearning.loadBooksFailed")}</p>
                  <button
                    type="button"
                    onClick={() => setReloadKey((key) => key + 1)}
                    className="mt-3 rounded-lg border border-[var(--border)] px-3 py-1.5 text-[12.5px] hover:bg-[var(--muted)]"
                  >
                    {t("Retry")}
                  </button>
                </div>
              ) : loadingBook || pages.length === 0 ? (
                <div
                  role="status"
                  className="flex items-center gap-2 text-sm text-[var(--muted-foreground)]"
                >
                  <Loader2
                    size={16}
                    className="animate-spin motion-reduce:animate-none"
                    aria-hidden
                  />
                  {t("Loading…")}
                </div>
              ) : layout === "scroll" ? (
                <div>
                  {pages.map((item, index) => (
                    <ReaderPageView
                      key={item.id}
                      bookId={bookId}
                      pageRef={item}
                      entry={entries.get(item.id)}
                      mode={mode}
                      pageNumber={index + 1}
                      pageCount={pageTotal}
                      cited={item.id === citedPage?.id}
                      lazy
                      rootRef={scrollRef}
                      onNear={loadPage}
                      loadReflow={loadText}
                      onOpenImage={openImage}
                      allowImageOpen={!pdfMounted}
                      pdfPage={pdfPageOf(index + 1)}
                      onPageImage={handlePageImage}
                    />
                  ))}
                </div>
              ) : currentIndex >= 0 ? (
                <ReaderPageView
                  key={pages[currentIndex].id}
                  bookId={bookId}
                  pageRef={pages[currentIndex]}
                  entry={entries.get(pages[currentIndex].id)}
                  mode={mode}
                  pageNumber={currentIndex + 1}
                  pageCount={pageTotal}
                  cited={pages[currentIndex].id === citedPage?.id}
                  lazy={false}
                  rootRef={scrollRef}
                  onNear={loadPage}
                  loadReflow={loadText}
                  onOpenImage={openImage}
                  allowImageOpen={!pdfMounted}
                  pdfPage={pdfPageOf(currentIndex + 1)}
                  onPageImage={handlePageImage}
                />
              ) : null}
            </div>
          </div>
          ) : null}
        </PageTapZones>
      </div>
      {/* Below the pages, not over them: the notice stays as long as they do. */}
      {pdfNotice ? (
        <div
          role="alert"
          data-reader-pdf-notice=""
          className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2 border-t border-[var(--border)] bg-[var(--card)] px-4 py-2 text-sm"
        >
          <p>{t("This document could not be opened.")}</p>
          <FileFailureActions book={book} onRetry={retryPdf} />
        </div>
      ) : null}
      {toast ? (
        <div
          role="status"
          aria-live="polite"
          className="pointer-events-none absolute inset-x-3 bottom-3 z-50 flex justify-center"
        >
          <div className="pointer-events-auto flex min-h-12 items-center gap-3 rounded-xl bg-[var(--foreground)] px-3 text-[13px] text-[var(--background)] shadow-lg">
            <span>{toast.message}</span>
            {toast.undo ? (
              <button
                type="button"
                onClick={() => {
                  const undo = toast.undo;
                  clearToast();
                  undo?.();
                }}
                className="min-h-11 min-w-11 rounded-lg px-2 font-medium text-[var(--background)] underline underline-offset-2 hover:opacity-80 focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--background)]"
              >
                {t("Undo")}
              </button>
            ) : null}
          </div>
        </div>
      ) : null}
      {viewer && viewerImage ? (
        <ReaderImageViewer
          images={galleryImages}
          activeKey={viewer.key}
          onSelect={selectImage}
          onClose={closeImage}
          fileNameFor={(image) => {
            const index = pages.findIndex((page) => page.id === image.pageId);
            const page = index >= 0 ? index + 1 : image.pageId;
            return ReaderImagePng.fileName(exportBase, page);
          }}
          onMessage={showToast}
        />
      ) : null}
    </div>
  );
}
