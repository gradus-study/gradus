// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useLayoutEffect, useMemo, useRef, type RefObject } from "react";

/** CSS height given to pages whose text has not arrived; see reader.css. */
const ESTIMATE_PROPERTY = "--tm-reader-reflow-estimate";
/** A closer estimate than this is not worth moving a thousand placeholders. */
const ESTIMATE_TOLERANCE = 0.2;
/** Heights are only re-estimated once the learner has stopped scrolling. */
const SCROLL_SETTLE_MS = 200;

const PAGE = "[data-reader-page-id]";
const TEXT_PAGE = ".tm-reader-page-slot-reflow";

interface Anchor {
  page: HTMLElement;
  pageTop: number;
  pageHeight: number;
  /** The first line on screen that will not be replaced, when there is one. */
  block: { element: Element; top: number } | null;
}

export interface ReadingAnchor {
  /**
   * Keep this page at the top edge until the learner moves. `into` is the share
   * of the page that lies above the edge, whatever height the page turns out to
   * have.
   */
  hold: (pageId: string, into?: number) => void;
  /** A jump is still being held, so the top edge says nothing new. */
  holding: () => boolean;
  /** Undo any movement of the reading position since it was last recorded. */
  settle: () => void;
}

export interface ReadingAnchorOptions {
  rootRef: RefObject<HTMLElement | null>;
  enabled: boolean;
  /** Changes with every page state; positions are settled in the same commit. */
  revision: unknown;
}

/** The first part of a settled page that is on screen, if any. */
function visibleBlock(page: HTMLElement, top: number, bottom: number): Anchor["block"] {
  if (page.dataset.readerAwaiting !== undefined) return null;
  for (const element of page.querySelectorAll("[data-reader-block-id], .tm-reader-original-image")) {
    const rect = element.getBoundingClientRect();
    if (rect.height > 0 && rect.bottom > top + 1 && rect.top < bottom) {
      return { element, top: rect.top - top };
    }
  }
  return null;
}

function measureAnchor(root: HTMLElement): Anchor | null {
  const { top, bottom, height } = root.getBoundingClientRect();
  // jsdom lays nothing out; there is no position to keep.
  if (height === 0) return null;
  const pages = root.querySelectorAll<HTMLElement>(PAGE);
  let low = 0;
  let high = pages.length - 1;
  let first = 0;
  while (low <= high) {
    const middle = (low + high) >> 1;
    if (pages[middle].getBoundingClientRect().top <= top + 1) {
      first = middle;
      low = middle + 1;
    } else {
      high = middle - 1;
    }
  }
  const page = pages[first];
  if (!page) return null;
  const rect = page.getBoundingClientRect();
  let block: Anchor["block"] = null;
  for (let index = first; index < pages.length && !block; index += 1) {
    if (pages[index].getBoundingClientRect().top >= bottom) break;
    block = visibleBlock(pages[index], top, bottom);
  }
  return { page, pageTop: rect.top - top, pageHeight: rect.height, block };
}

/**
 * Whether something other than this hook scrolled during a jump. Screen
 * readers and find-in-page do so without any input event. Content that gets
 * shorter can only pull the position back to the new end.
 */
function scrolledAway(root: HTMLElement, expected: number): boolean {
  const moved = root.scrollTop - expected;
  const atEnd = root.scrollTop + root.clientHeight >= root.scrollHeight - 1;
  return moved > 2 || (moved < -2 && !atEnd);
}

function median(values: number[]): number {
  return values.sort((a, b) => a - b)[values.length >> 1];
}

/**
 * Keeps what the learner is reading in place while pages around it change height.
 *
 * The browser's own scroll anchoring is not enough here. After a jump the page
 * before the target often still shares a fraction of a pixel with the top
 * edge; the browser then anchors to that page, so its arriving text pushes the
 * target down and the reader reports the page before. Safari has no scroll
 * anchoring at all. Where the browser did keep the place, nothing is written.
 */
export function useReadingAnchor({
  rootRef,
  enabled,
  revision,
}: ReadingAnchorOptions): ReadingAnchor {
  const enabledRef = useRef(enabled);
  const anchorRef = useRef<Anchor | null>(null);
  const heldRef = useRef<{ pageId: string; into: number } | null>(null);
  /** Scroll position as this hook last left it during a jump. */
  const heldTopRef = useRef(0);

  const record = useCallback((root: HTMLElement) => {
    anchorRef.current = measureAnchor(root);
  }, []);

  const release = useCallback((root: HTMLElement) => {
    if (heldRef.current === null) return;
    heldRef.current = null;
    root.style.removeProperty("overflow-anchor");
    record(root);
  }, [record]);

  const heldPage = useCallback((root: HTMLElement) => {
    const held = heldRef.current;
    return held === null
      ? null
      : root.querySelector<HTMLElement>(`[data-reader-page-id="${CSS.escape(held.pageId)}"]`);
  }, []);

  const settle = useCallback(() => {
    const root = rootRef.current;
    if (!enabledRef.current || !root) return;
    const rootRect = root.getBoundingClientRect();
    if (rootRect.height === 0) return;
    const held = heldPage(root);
    const anchor = anchorRef.current;
    if (held && scrolledAway(root, heldTopRef.current)) {
      release(root);
      return;
    }
    let moved = 0;
    if (held) {
      const rect = held.getBoundingClientRect();
      moved = rect.top + (heldRef.current?.into ?? 0) * rect.height - rootRect.top;
    } else if (anchor?.block?.element.isConnected) {
      moved = anchor.block.element.getBoundingClientRect().top - rootRect.top - anchor.block.top;
    } else if (anchor?.page.isConnected) {
      const rect = anchor.page.getBoundingClientRect();
      // The page under the top edge was replaced as a whole; staying equally
      // far into it is the closest thing to the same place.
      const share = anchor.pageTop < 0 && anchor.pageHeight > 0 ? rect.height / anchor.pageHeight : 1;
      moved = rect.top - rootRect.top - anchor.pageTop * share;
    }
    // Leaving the anchor untouched below a pixel keeps rounding from adding up.
    if (Math.abs(moved) >= 1) {
      root.scrollTop += moved;
      record(root);
    } else if (!anchor) {
      record(root);
    }
    heldTopRef.current = root.scrollTop;
  }, [heldPage, record, release, rootRef]);

  useLayoutEffect(() => {
    enabledRef.current = enabled;
    const root = rootRef.current;
    if (!enabled || !root) return;
    record(root);

    let timer: ReturnType<typeof setTimeout> | null = null;
    let lastScroll = 0;
    const estimate = () => {
      timer = null;
      const wait = lastScroll + SCROLL_SETTLE_MS - performance.now();
      if (wait > 0) {
        timer = setTimeout(estimate, wait);
        return;
      }
      const heights = Array.from(
        root.querySelectorAll<HTMLElement>(TEXT_PAGE),
        (page) => page.offsetHeight,
      ).filter((height) => height > 0);
      if (heights.length === 0) return;
      const next = median(heights);
      const current = Number.parseFloat(root.style.getPropertyValue(ESTIMATE_PROPERTY));
      if (Math.abs(next - current) <= current * ESTIMATE_TOLERANCE) return;
      settle();
      root.style.setProperty(ESTIMATE_PROPERTY, `${next}px`);
      settle();
    };

    const onInput = () => release(root);
    const onScroll = () => {
      lastScroll = performance.now();
      if (!heldPage(root)) record(root);
      else if (scrolledAway(root, heldTopRef.current)) release(root);
    };
    const inputs = ["wheel", "touchmove", "pointerdown"] as const;
    root.addEventListener("scroll", onScroll, { passive: true });
    for (const input of inputs) root.addEventListener(input, onInput, { passive: true });
    window.addEventListener("keydown", onInput, { capture: true });

    // Formulas, figures and fonts change heights without a render.
    const observer =
      typeof ResizeObserver === "undefined"
        ? null
        : new ResizeObserver(() => {
            settle();
            timer ??= setTimeout(estimate, 0);
          });
    observer?.observe(root);
    if (root.firstElementChild) observer?.observe(root.firstElementChild);
    return () => {
      enabledRef.current = false;
      heldRef.current = null;
      anchorRef.current = null;
      root.style.removeProperty(ESTIMATE_PROPERTY);
      root.style.removeProperty("overflow-anchor");
      root.removeEventListener("scroll", onScroll);
      for (const input of inputs) root.removeEventListener(input, onInput);
      window.removeEventListener("keydown", onInput, { capture: true });
      observer?.disconnect();
      if (timer !== null) clearTimeout(timer);
    };
  }, [enabled, heldPage, record, release, rootRef, settle]);

  // Before paint and before any scroll event can record the moved positions.
  useLayoutEffect(settle, [revision, settle]);

  return useMemo(
    () => ({
      hold: (pageId, into = 0) => {
        // Other views place their own pages; a jump there must not return here.
        const root = rootRef.current;
        if (!enabledRef.current || !root) return;
        heldRef.current = { pageId, into };
        heldTopRef.current = root.scrollTop;
        // With the browser's own correction off, only a scroll moves scrollTop.
        root.style.setProperty("overflow-anchor", "none");
      },
      holding: () => enabledRef.current && heldRef.current !== null,
      settle,
    }),
    [rootRef, settle],
  );
}
