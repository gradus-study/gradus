// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import "katex/dist/katex.min.css";

import {
  memo,
  useEffect,
  useId,
  useRef,
  useState,
  useSyncExternalStore,
  type KeyboardEvent,
  type MouseEvent,
  type RefObject,
} from "react";
import { Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { FORMULA_HINT_ID, FormulaClickCopy } from "@/components/common/FormulaCopy";
import {
  ReaderImageGallery,
  pageGeometryFor,
  rememberPageGeometry,
  subscribePageGeometry,
  type ReaderPage,
  type ReaderPageRef,
  type ReaderViewMode,
} from "@/lib/reader";

import { useLazyPage } from "./useLazyPage";
import type { ReaderPageEntry } from "./useReaderPages";

const KATEX_OPTIONS = {
  trust: false,
  throwOnError: false,
  maxExpand: 1000,
  maxSize: 20,
} as const;

/**
 * How far ahead text is requested. A wheel flick covers about 2500 px in the
 * second an answer may take; page images are heavier and keep the short reach.
 */
const TEXT_PRELOAD_MARGIN = 2500;
/** How long a page on screen may stay empty before its image fills in. */
const TEXT_PATIENCE_MS = 1500;
const TEXT_PATIENCE_STEP_MS = 500;

/**
 * The reflowed page body, kept out of the page slot's own re-renders.
 *
 * React rebuilds injected HTML when the surrounding tree re-renders, so a
 * state change in the slot would replace the figures and drop keyboard focus
 * mid-interaction. The page object stays
 * stable while the book is on screen, so memoising this subtree keeps the
 * figures — and the focus inside them — in place.
 */
const ReaderPageProse = memo(function ReaderPageProse({
  page,
  proseRef,
  onOpenImage,
}: {
  page: ReaderPage;
  proseRef: RefObject<HTMLDivElement | null>;
  onOpenImage: (imageKey: string, trigger: HTMLElement) => void;
}) {
  useEffect(() => {
    const prose = proseRef.current;
    if (!prose) return;
    // The server marks every formula, so a dollar sign in prose stays text.
    const formulas = Array.from(
      prose.querySelectorAll<HTMLElement>(".tm-reader-math:not([data-reader-math])"),
    );
    // Tables and captions have no formula markup, only `$` delimiters.
    const delimited = Array.from(
      prose.querySelectorAll<HTMLElement>(".tm-reader-dollar-math"),
    ).filter((element) => element.textContent?.includes("$"));
    if (!formulas.length && !delimited.length) return;
    let cancelled = false;
    void Promise.all([
      import("katex"),
      delimited.length ? import("katex/contrib/auto-render") : null,
    ]).then(([{ default: katex }, autoRender]) => {
      if (cancelled) return;
      for (const formula of formulas) {
        const latex = formula.textContent ?? "";
        formula.dataset.readerMath = "";
        katex.render(latex, formula, {
          ...KATEX_OPTIONS,
          displayMode: formula.classList.contains("tm-reader-math-display"),
        });
      }
      for (const element of delimited) {
        autoRender?.default(element, {
          ...KATEX_OPTIONS,
          delimiters: [
            { left: "$$", right: "$$", display: true },
            { left: "$", right: "$", display: false },
          ],
          ignoredClasses: ["katex"],
        });
      }
      // What FormulaBlock does in an answer: focusable, so Enter copies it too.
      for (const display of prose.querySelectorAll(".katex-display")) {
        const block = display.parentElement;
        if (!block) continue;
        block.dataset.formulaBlock = "";
        block.tabIndex = 0;
        block.setAttribute("aria-describedby", FORMULA_HINT_ID);
      }
    });
    return () => { cancelled = true; };
  });

  const openReflowImage = (image: HTMLImageElement) => {
    const images = Array.from(
      proseRef.current?.querySelectorAll<HTMLImageElement>("img[src]") ?? [],
    );
    const ordinal = images.indexOf(image);
    if (ordinal < 0) return;
    onOpenImage(ReaderImageGallery.blockImageKey(page.id, ordinal), image);
  };

  const handleProseClick = (event: MouseEvent<HTMLDivElement>) => {
    const image = (event.target as Element | null)?.closest?.("img[src]");
    if (!(image instanceof HTMLImageElement)) return;
    event.preventDefault();
    event.stopPropagation();
    openReflowImage(image);
  };

  const handleProseKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const image = event.target;
    if (!(image instanceof HTMLImageElement)) return;
    event.preventDefault();
    event.stopPropagation();
    openReflowImage(image);
  };

  return (
    <div
      ref={proseRef}
      className="tm-reader-prose"
      data-reader-reflow
      onClick={handleProseClick}
      onKeyDown={handleProseKeyDown}
    >
      {page.blocks.map((block) => (
        <div
          key={block.id}
          data-reader-block-id={block.id}
          dangerouslySetInnerHTML={{ __html: block.html }}
        />
      ))}
    </div>
  );
});

export interface ReaderPageViewProps {
  /** Namespaces the cached page geometry; empty for isolated unit renders. */
  bookId?: string;
  pageRef: ReaderPageRef;
  entry: ReaderPageEntry | undefined;
  mode: ReaderViewMode;
  pageNumber: number;
  /** Null while it is not known. */
  pageCount: number | null;
  /** This is the page the citation that opened the reader names. */
  cited?: boolean;
  /** Scroll mode fetches near the viewport; paged mode fetches its one page. */
  lazy: boolean;
  rootRef: RefObject<HTMLElement | null>;
  onNear: (pageId: string) => void;
  /**
   * Asks for the reflow of a pending page; absent when the source has none. The
   * signal cancels the request once the learner leaves the page or the mode.
   */
  loadReflow?: (pageId: string, signal: AbortSignal) => Promise<void>;
  /** Opens the shared image lightbox at an image this page renders. */
  onOpenImage: (imageKey: string, trigger: HTMLElement) => void;
  /**
   * Whether the whole-page image opens the shared lightbox. The original PDF
   * reader turns this off while its page images are only a loading stand-in:
   * that surface has no copy/save actions in either state.
   */
  allowImageOpen?: boolean;
  /**
   * For a page of a file: whether the PDF itself may still show it. A page image
   * that fails meanwhile is no news to the learner; the page just keeps loading.
   */
  pdfPage?: "awaited" | "failed";
  onPageImage?: (pageId: string, outcome: "shown" | "failed") => void;
}

/**
 * The page's reserved shape. The store keeps one object per shape, so a page
 * decoding elsewhere in the book re-renders only the slots whose shape it
 * changes, not every page of a thousand-page book.
 */
function usePageGeometry(bookId: string, pageId: string) {
  const read = () => pageGeometryFor(bookId, pageId);
  return useSyncExternalStore(subscribePageGeometry, read, read);
}

/**
 * One page in the book: a placeholder until fetched, then either the reflowed
 * blocks or the original page image. A fallback notice is spoken by screen
 * readers but has no visible chrome: the page itself already says what it is.
 *
 * Memoised because the column mounts a slot for every page of the book and
 * re-renders whenever the current page changes while scrolling.
 */
export const ReaderPageView = memo(function ReaderPageView({
  bookId = "",
  pageRef,
  entry,
  mode,
  pageNumber,
  pageCount,
  cited = false,
  lazy,
  rootRef,
  onNear,
  loadReflow,
  onOpenImage,
  allowImageOpen = true,
  pdfPage,
  onPageImage,
}: ReaderPageViewProps) {
  const { t } = useTranslation();
  const [imageFailed, setImageFailed] = useState(false);
  const proseRef = useRef<HTMLDivElement>(null);
  const page = entry?.status === "ready" ? entry.page : null;
  // The page image's URL has no size hint, so reserve the page's shape before
  // the browser has decoded it. Geometry is shared across pages: when page 1
  // decodes, its book-wide ratio updates every placeholder still waiting for
  // data, so a later page's reserve is the height its image will really take.
  const pageGeometry = usePageGeometry(bookId, pageRef.id);
  const aspectRatio = `${pageGeometry.width} / ${pageGeometry.height}`;
  // The scrolling text column waits for text. One page at a time, and views of
  // a source without reflow, keep showing the page itself first.
  const textColumn = lazy && mode === "reflow" && loadReflow !== undefined;
  const reflowPending = page?.reflowPending === true;
  const [imageLoaded, setImageLoaded] = useState(false);
  const { elementRef, near } = useLazyPage<HTMLDivElement>({
    rootRef,
    lazy,
    margin: textColumn && (!page || reflowPending) ? TEXT_PRELOAD_MARGIN : undefined,
    onNear: () => onNear(pageRef.id),
  });
  const [reflowFailed, setReflowFailed] = useState(false);
  useEffect(() => {
    if (mode !== "reflow" || !near || !reflowPending || !loadReflow) return;
    const abort = new AbortController();
    loadReflow(pageRef.id, abort.signal).catch(() => {
      if (!abort.signal.aborted) setReflowFailed(true);
    });
    return () => {
      abort.abort();
      setReflowFailed(false);
    };
  }, [loadReflow, mode, near, pageRef.id, reflowPending]);
  // The first page of a large book waits for one scan of its whole text, and a
  // busy server can take seconds. An empty page would leave nothing to read, so
  // a page that stays on screen without text shows its image after a while.
  const [patienceOver, setPatienceOver] = useState(false);
  const awaitsText = textColumn && reflowPending && !reflowFailed && !patienceOver;
  useEffect(() => {
    if (!awaitsText || !near) return;
    let waited = 0;
    const timer = setInterval(() => {
      const slot = elementRef.current?.getBoundingClientRect();
      const view = rootRef.current?.getBoundingClientRect();
      const onScreen = !slot || !view || (slot.bottom >= view.top && slot.top <= view.bottom);
      waited = onScreen ? waited + TEXT_PATIENCE_STEP_MS : 0;
      if (waited >= TEXT_PATIENCE_MS) setPatienceOver(true);
    }, TEXT_PATIENCE_STEP_MS);
    return () => clearInterval(timer);
  }, [awaitsText, elementRef, near, rootRef]);
  const titleId = useId();
  const pageLabel =
    pageCount === null
      ? t("Page {{page}}", { page: pageNumber })
      : t("Page {{page}} of {{pages}}", { page: pageNumber, pages: pageCount });
  const title = page?.title.trim() || t("Page {{page}}", { page: pageNumber });

  // Reflowed HTML comes from the server; mark its figures as the clickable
  // lightbox triggers they are, including for the keyboard. React may rebuild
  // the injected HTML on any parent render, so this runs after every commit.
  useEffect(() => {
    const prose = proseRef.current;
    if (!prose || !page) return;
    const images = Array.from(prose.querySelectorAll<HTMLImageElement>("img[src]"));
    images.forEach((image, index) => {
      image.tabIndex = 0;
      image.dataset.readerImage = ReaderImageGallery.blockImageKey(page.id, index);
      image.setAttribute("role", "button");
      image.setAttribute("aria-haspopup", "dialog");
      if (!image.getAttribute("alt")) image.setAttribute("aria-label", t("Image viewer"));
    });
  });

  if (!page || awaitsText) {
    const loading = entry?.status === "loading" || (awaitsText && near);
    return (
      <div
        ref={elementRef}
        data-reader-page-id={pageRef.id}
        aria-busy={loading ? true : undefined}
        className={`tm-reader-page-slot tm-reader-page-placeholder ${
          textColumn ? "tm-reader-page-placeholder-text" : ""
        }`}
        data-reader-awaiting=""
        style={{ aspectRatio }}
        data-reader-page-aspect={aspectRatio}
      >
        {entry?.status === "error" ? (
          <div role="alert" className="flex flex-col items-start gap-3 p-5 text-sm">
            <p>{t("This page could not be rendered.")}</p>
            <button
              type="button"
              onClick={() => onNear(pageRef.id)}
              className="rounded-lg border border-[var(--border)] px-3 py-1.5 text-[12.5px] hover:bg-[var(--muted)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--ring)]"
            >
              {t("Retry")}
            </button>
          </div>
        ) : loading ? (
          <div role="status" className="flex h-full items-center justify-center">
            <Loader2
              size={16}
              className="animate-spin text-[var(--muted-foreground)] motion-reduce:animate-none"
              aria-hidden
            />
            <span className="sr-only">{t("Loading…")}</span>
          </div>
        ) : null}
      </div>
    );
  }

  const showImage = mode === "original" || page.quality !== "ok" || page.blocks.length === 0;
  const fallbackMessage =
    mode === "reflow"
      ? page.quality === "low"
        ? t("This page’s reflow is low quality. Showing the original page.")
        : reflowPending
          ? reflowFailed
            ? t("Couldn’t load this page’s reflowed text. Showing the original page.")
            : ""
        : page.quality === "missing" || page.blocks.length === 0
          ? t("This page has no reflowed text yet. Showing the original page.")
          : ""
      : "";

  if (showImage) {
    // Pages without text can pass by quickly too: an image nobody reached is
    // taken out again, which cancels its request.
    const imageWanted = !textColumn || near || imageLoaded;
    const pageImage =
      page.imageUrl && !imageFailed && imageWanted ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img
          src={page.imageUrl}
          alt={pageLabel}
          width={pageGeometry.width}
          height={pageGeometry.height}
          onLoad={(event) => {
            setImageLoaded(true);
            onPageImage?.(pageRef.id, "shown");
            const image = event.currentTarget;
            // The shared geometry store publishes the change; the subscription
            // above re-renders this page with the exact ratio when it differs
            // from the reserve.
            rememberPageGeometry(
              bookId,
              pageRef.id,
              image.naturalWidth,
              image.naturalHeight,
            );
          }}
          onError={() => {
            setImageFailed(true);
            onPageImage?.(pageRef.id, "failed");
          }}
          className="tm-reader-original-image"
        />
      ) : null;
    return (
      <div
        ref={elementRef}
        data-reader-page-id={pageRef.id}
        data-reader-awaiting={textColumn && reflowPending ? "" : undefined}
        className="tm-reader-page-slot tm-reader-page-slot-original relative"
        data-reader-page-aspect={aspectRatio}
      >
        <article
          aria-labelledby={titleId}
          data-reader-original
          data-reader-cited={cited ? "true" : undefined}
          className="tm-reader-original"
        >
          {cited ? (
            <header className="tm-reader-original-head">
              <span className="tm-reader-original-cited">{t("Cited page")}</span>
            </header>
          ) : null}
          {/* The page's title stays in the accessibility tree; no visible
              page label competes with the one in the reader header. */}
          <h2 id={titleId} className="sr-only">
            {title}
          </h2>
          {fallbackMessage ? <p className="sr-only">{fallbackMessage}</p> : null}
          {pageImage || !imageWanted ? (
            // The page image is a server render, not decorative. Normally it
            // is the lightbox trigger; the original PDF reader suppresses
            // that while the image is only a loading stand-in.
            allowImageOpen ? (
              <button
                type="button"
                data-reader-image={ReaderImageGallery.pageImageKey(page.id)}
                aria-haspopup="dialog"
                aria-label={`${pageLabel}. ${t("Image viewer")}`}
                onClick={(event) =>
                  onOpenImage(
                    ReaderImageGallery.pageImageKey(page.id),
                    event.currentTarget,
                  )
                }
                className="tm-reader-original-image-button"
                // The page always fills its slot. Original-mode zoom widens the
                // reading column itself (ReaderScreen), so the overflow belongs
                // to the column and the scroll area can start at the page's own
                // left edge instead of leaving a centred gutter on one side.
                style={{ aspectRatio }}
              >
                {pageImage}
              </button>
            ) : (
              <div
                className="tm-reader-original-image-button cursor-default"
                style={{ aspectRatio, cursor: "default" }}
              >
                {pageImage}
              </div>
            )
          ) : pdfPage === "awaited" ? (
            <div
              role="status"
              className="flex items-center justify-center"
              style={{ aspectRatio }}
            >
              <Loader2
                size={16}
                className="animate-spin text-[var(--muted-foreground)] motion-reduce:animate-none"
                aria-hidden
              />
              <span className="sr-only">{t("Loading…")}</span>
            </div>
          ) : (
            <div role="status" className="tm-reader-original-error">
              <p>
                {pdfPage === "failed"
                  ? t("This page could not be rendered.")
                  : t("Failed to load image.")}
              </p>
              {page.imageUrl ? (
                <button
                  type="button"
                  onClick={() => setImageFailed(false)}
                  className="mt-3 rounded-lg border border-[var(--border)] px-3 py-1.5 text-[12.5px] hover:bg-[var(--muted)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--ring)]"
                >
                  {t("Retry")}
                </button>
              ) : null}
            </div>
          )}
        </article>
      </div>
    );
  }

  return (
    <div
      ref={elementRef}
      data-reader-page-id={pageRef.id}
      className="tm-reader-page-slot tm-reader-page-slot-reflow relative"
    >
      <article
        aria-labelledby={titleId}
        data-reader-cited={cited ? "true" : undefined}
        className={`tm-reader-reflow ${
          cited ? "border-l-4 border-l-[var(--primary)]" : ""
        }`}
      >
        {cited || page.chapterTitle || page.title.trim() ? (
          <header className="mb-6 border-b border-[var(--border)] pb-4">
            {cited ? (
              <p className="mb-2 inline-flex rounded-full bg-[var(--primary)]/10 px-2 py-0.5 text-[11px] font-medium text-[var(--primary)]">
                {t("Cited page")}
              </p>
            ) : null}
            {page.chapterTitle ? (
              <p className="mb-1 text-[12px] text-[var(--muted-foreground)]">
                {page.chapterTitle}
              </p>
            ) : null}
            <h2
              id={titleId}
              className={
                page.title.trim()
                  ? "tm-reader-page-title text-[24px] leading-snug"
                  : "sr-only"
              }
            >
              {title}
            </h2>
          </header>
        ) : null}
        <ReaderPageProse
          page={page}
          proseRef={proseRef}
          onOpenImage={onOpenImage}
        />
      </article>
      <FormulaClickCopy scopeRef={proseRef} />
    </div>
  );
});
