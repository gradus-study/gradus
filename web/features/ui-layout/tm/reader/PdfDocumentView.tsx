"use client";
// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/reading/PdfDocumentView.tsx.

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type RefObject,
} from "react";
import { Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";
import { showPdf, type PdfState, type PdfView } from "@/page-view/pdf-view";

export interface JumpRequest {
  locator: number;
  /** Changes on every request so repeats of the same target still fire. */
  nonce: number;
}

export interface PdfDocumentViewProps {
  url: string;
  hasOpeningIndex?: boolean;
  jump: JumpRequest | null;
  onVisibleLocatorChange?: (locator: number) => void;
  /** The document's real page count, reported once it has opened. */
  onPageCountChange: (count: number) => void;
  /** The document could not be opened; the reader falls back to page images. */
  onLoadError: () => void;
  /** The requested page, or the last one before it, has been scrolled into view. */
  onJumpHandled: (locator: number) => void;
  /** Receives this view's scroll element. */
  scrollContainerRef: RefObject<HTMLDivElement | null>;
  /** Landmark and keyboard semantics, once this view is the reading column. */
  scrollRole?: string;
  scrollTabIndex?: number;
  scrollAriaLabel?: string;
  /** The page being read is on its canvas, so the reader can hand over to it. */
  onPagePainted: (locator: number) => void;
  /** A page that PDF.js cannot draw, so `onPagePainted` will not follow. */
  onPagePaintFailed: (locator: number) => void;
  className: string;
  maxPageWidth: number;
  /** Page zoom as a percentage of the fitted width. The reader keeps it, for its page images too. */
  zoom: number;
}

const UNOPENED: PdfState = {
  is: "loading", page: 1, pageCount: null, zoom: 1, pageIs: "drawing",
  canSelectText: null, isSelectingArea: false,
};

/** The framework-free PDF part of `page-view/`, as the reader of this interface uses it. */
export function PdfDocumentView({
  url, hasOpeningIndex, jump, onVisibleLocatorChange, onPageCountChange, onLoadError, onJumpHandled,
  scrollContainerRef, scrollRole, scrollTabIndex, scrollAriaLabel,
  onPagePainted, onPagePaintFailed, className, maxPageWidth, zoom,
}: PdfDocumentViewProps) {
  const { t } = useTranslation();
  const boxRef = useRef<HTMLDivElement | null>(null);
  const [view, setView] = useState<PdfView | null>(null);
  const [state, setState] = useState(UNOPENED);
  const failedText = t("This page could not be rendered.");
  const startRef = useRef({ page: jump?.locator ?? 1, zoom: zoom / 100, maxPageWidth, failedText });

  const attach = useCallback((node: HTMLDivElement | null) => {
    boxRef.current = node;
    scrollContainerRef.current = node;
  }, [scrollContainerRef]);

  const onLoadErrorRef = useRef(onLoadError);
  useLayoutEffect(() => {
    onLoadErrorRef.current = onLoadError;
  }, [onLoadError]);

  useEffect(() => {
    const opened = showPdf(boxRef.current!, {
      url, hasOpeningIndex, ...startRef.current, hasGestures: false,
    });
    const stop = opened.state.subscribe(() => {
      const next = opened.state.get();
      setState(next);
      // In the same commit, so that the page images are back without an empty frame.
      if (next.is === "failed") onLoadErrorRef.current();
    });
    setState(opened.state.get());
    setView(opened);
    return () => {
      stop();
      opened.destroy();
    };
  }, [url, hasOpeningIndex]);

  // Before the reader restores the place that it noted for this zoom.
  useLayoutEffect(() => view?.zoomTo(zoom / 100), [view, zoom]);

  const { is, page, pageCount, pageIs } = state;
  useEffect(() => {
    if (pageCount !== null) onPageCountChange(pageCount);
  }, [pageCount, onPageCountChange]);
  useEffect(() => {
    if (!view || !jump || is !== "ready") return;
    view.goTo(jump.locator);
    onJumpHandled(view.state.get().page);
  }, [view, jump, is, onJumpHandled]);
  useEffect(() => {
    onVisibleLocatorChange?.(page);
  }, [page, onVisibleLocatorChange]);
  useEffect(() => {
    // Also after a jump to a page that was drawn before: the reader may only listen now.
    if (is === "ready" && pageIs === "drawn") onPagePainted(page);
    if (is === "ready" && pageIs === "failed") onPagePaintFailed(page);
  }, [is, page, pageIs, jump, onPagePainted, onPagePaintFailed]);

  return (
    <>
      <div
        ref={attach}
        data-reader-pdf-surface=""
        role={scrollRole}
        tabIndex={scrollTabIndex}
        aria-label={scrollAriaLabel}
        className={`dt-reader-scroll h-full bg-[var(--secondary)] px-6 py-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-[var(--ring)] ${className}`}
      />
      {is === "loading" ? (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center gap-2 text-[12px] text-[var(--muted-foreground)]">
          <Loader2 size={14} className="animate-spin" />
          {t("Opening document…")}
        </div>
      ) : null}
      {/* Below the page images nobody could see or reach it. */}
      {scrollRole && is === "ready" && pageIs === "failed" ? (
        <div
          role="alert"
          data-reader-pdf-page-notice=""
          className="absolute inset-x-0 bottom-0 flex flex-wrap items-center justify-center gap-x-4 gap-y-2 border-t border-[var(--border)] bg-[var(--card)] px-4 py-2 text-sm"
        >
          <p>{t("Page {{page}} could not be shown.", { page })}</p>
          <button
            type="button"
            onClick={() => view?.retry()}
            className="rounded-lg border border-[var(--border)] px-3 py-1.5 text-[12.5px] hover:bg-[var(--muted)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--ring)]"
          >
            {t("Retry")}
          </button>
        </div>
      ) : null}
    </>
  );
}
