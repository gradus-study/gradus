// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";

/** How far ahead of the viewport a page is fetched. */
const PRELOAD_MARGIN = 900;

export interface LazyPageOptions {
  rootRef: RefObject<HTMLElement | null>;
  /** Scroll mode watches the viewport; paged mode loads its single page at once. */
  lazy: boolean;
  /** How many pixels above and below the viewport still count as near. */
  margin?: number;
  onNear: () => void;
}

/**
 * Returns the element ref a page section must use, and whether the page is
 * within reach of the viewport right now (it turns false again when the learner
 * scrolls away, so work for the page can be cancelled). When `lazy` is on the page
 * is requested once it comes within one screen of the scroll viewport;
 * otherwise (and in environments without IntersectionObserver) it is requested
 * on mount so the reader still works.
 */
export function useLazyPage<T extends HTMLElement = HTMLElement>({
  rootRef,
  lazy,
  margin = PRELOAD_MARGIN,
  onNear,
}: LazyPageOptions) {
  const elementRef = useRef<T | null>(null);
  // Which reach the page was last seen inside of. A changed reach says nothing
  // until it is observed, or pages far away would count as near at once.
  const [seenWithin, setSeenWithin] = useState<number | null>(null);
  const onNearRef = useRef(onNear);
  useLayoutEffect(() => {
    onNearRef.current = onNear;
  }, [onNear]);

  useEffect(() => {
    if (!lazy) {
      onNearRef.current();
      return;
    }
    const element = elementRef.current;
    if (!element || typeof IntersectionObserver === "undefined") {
      onNearRef.current();
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) onNearRef.current();
        // Entries are queued in order; the last one is the present state.
        const intersecting = entries[entries.length - 1]?.isIntersecting ?? false;
        setSeenWithin(intersecting ? margin : null);
      },
      { root: rootRef.current, rootMargin: `${margin}px 0px`, threshold: 0 },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [lazy, margin, rootRef]);

  const near = !lazy || typeof IntersectionObserver === "undefined" || seenWithin === margin;
  return { elementRef, near };
}
