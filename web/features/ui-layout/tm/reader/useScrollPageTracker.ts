// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useLayoutEffect, useRef, type RefObject } from "react";

export interface ScrollPageTrackerOptions {
  rootRef: RefObject<HTMLElement | null>;
  pageIds: readonly string[];
  enabled: boolean;
  onActivePageChange: (pageId: string) => void;
  /**
   * Progress that the learner did not ask for is not a page turn. A zoom
   * gesture reflows every slot under the same scroll offset, so the slot at
   * the top edge can change without anybody scrolling; while this returns
   * false those measurements are dropped and the next real scroll reports the
   * page again.
   */
  shouldReport?: () => boolean;
  /** Puts the reading position back before the page under it is read. */
  beforeMeasure?: () => void;
}

/**
 * The page whose slot starts at or above the scroll area's top edge — the last
 * page in book order whose top has passed that edge, or the first page while
 * the edge is still in the column's top padding. Measured from the DOM
 * because a coarse intersection band would report the next page as soon as it
 * entered the band, which is well before its top reaches the edge.
 */
function measureTopPage(root: HTMLElement): string | null {
  const rootTop = root.getBoundingClientRect().top;
  const slots = root.querySelectorAll<HTMLElement>("[data-reader-page-id]");
  // Slots are in book order, so their tops are monotonic: binary search keeps
  // a long book's per-frame measurement to O(log n) layout reads.
  let low = 0;
  let high = slots.length - 1;
  let active: string | null = null;
  while (low <= high) {
    const middle = (low + high) >> 1;
    const element = slots[middle];
    const rect = element.getBoundingClientRect();
    // jsdom reports 0×0 for every element; skip it rather than treating the
    // whole book as sharing the top edge.
    if (rect.width === 0 && rect.height === 0) return null;
    if (rect.top <= rootTop + 1) {
      active = element.dataset.readerPageId ?? active;
      low = middle + 1;
    } else {
      high = middle - 1;
    }
  }
  // The observer cannot answer this case: it only names pages whose visibility
  // changed, so a first page that shrank would hand its place to the second.
  return active ?? slots[0]?.dataset.readerPageId ?? null;
}

/**
 * Reports which page sits under the viewport's top edge while scrolling.
 *
 * Every page slot is observed from the start, including unloaded
 * placeholders, so the reported page does not depend on which pages have
 * finished loading. Scroll events re-measure the slot positions (so scrolling
 * up works too), the observer catches first paint and pages growing after
 * load, and the exact page is always read from the slots. When a gap between
 * slots fills the edge, the previous page stays current instead of flickering
 * to nothing.
 */
export function useScrollPageTracker({
  rootRef,
  pageIds,
  enabled,
  onActivePageChange,
  shouldReport,
  beforeMeasure,
}: ScrollPageTrackerOptions): void {
  const onChangeRef = useRef(onActivePageChange);
  useLayoutEffect(() => {
    onChangeRef.current = onActivePageChange;
  }, [onActivePageChange]);

  const shouldReportRef = useRef(shouldReport);
  useLayoutEffect(() => {
    shouldReportRef.current = shouldReport;
  }, [shouldReport]);

  const beforeMeasureRef = useRef(beforeMeasure);
  useLayoutEffect(() => {
    beforeMeasureRef.current = beforeMeasure;
  }, [beforeMeasure]);

  const lastReportedRef = useRef<string | null>(null);

  useEffect(() => {
    lastReportedRef.current = null;
    if (!enabled || pageIds.length === 0) return;
    const root = rootRef.current;
    if (!root) return;

    const order = new Map(pageIds.map((pageId, index) => [pageId, index]));
    const report = (pageId: string | null) => {
      if (!pageId || pageId === lastReportedRef.current) return;
      if (shouldReportRef.current && !shouldReportRef.current()) return;
      lastReportedRef.current = pageId;
      onChangeRef.current(pageId);
    };

    // Geometry is authoritative: scrolling up does not change any page's
    // intersection with the viewport, so the observer alone would miss it.
    const reportMeasured = () => {
      beforeMeasureRef.current?.();
      const measured = measureTopPage(root);
      if (measured) {
        report(measured);
        return true;
      }
      return false;
    };

    let frame: number | null = null;
    const scheduleMeasure = () => {
      if (frame !== null) return;
      if (typeof requestAnimationFrame !== "function") {
        frame = null;
        reportMeasured();
        return;
      }
      frame = requestAnimationFrame(() => {
        frame = null;
        reportMeasured();
      });
    };
    root.addEventListener("scroll", scheduleMeasure, { passive: true });

    let observer: IntersectionObserver | null = null;
    if (typeof IntersectionObserver !== "undefined") {
      observer = new IntersectionObserver(
        (entries) => {
          // The observer catches the first paint and pages growing after load.
          if (reportMeasured()) return;
          // No layout information (jsdom): the first visible page is the
          // book's current page. Picking the last visible one would jump ahead
          // as soon as the next page peeks in at the bottom of the viewport.
          let candidate: { pageId: string; index: number } | null = null;
          for (const entry of entries) {
            if (!entry.isIntersecting) continue;
            const target = entry.target as HTMLElement;
            const pageId = target.dataset.readerPageId;
            if (!pageId) continue;
            const index = order.get(pageId);
            if (index === undefined) continue;
            if (!candidate || index < candidate.index) candidate = { pageId, index };
          }
          if (candidate) report(candidate.pageId);
        },
        { root, rootMargin: "0px", threshold: 0 },
      );
      for (const element of root.querySelectorAll<HTMLElement>("[data-reader-page-id]")) {
        observer.observe(element);
      }
    }

    reportMeasured();
    return () => {
      root.removeEventListener("scroll", scheduleMeasure);
      if (frame !== null) cancelAnimationFrame(frame);
      observer?.disconnect();
    };
  }, [enabled, pageIds, rootRef]);
}
