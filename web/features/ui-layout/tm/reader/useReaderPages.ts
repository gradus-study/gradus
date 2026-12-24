// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  ReaderPageCache,
  readerPageCacheFor,
  type ReaderDataSource,
  type ReaderPage,
} from "@/lib/reader";

export type ReaderPageEntry =
  | { status: "loading" }
  | { status: "ready"; page: ReaderPage }
  | { status: "error" };

export interface ReaderPagesState {
  entries: ReadonlyMap<string, ReaderPageEntry>;
  loadPage: (pageId: string) => void;
  /**
   * Fetch the reflow of a page that is still pending. Rejects when the request
   * fails or `signal` cancels it; the page then stays as it is.
   */
  loadReflow: (pageId: string, signal: AbortSignal) => Promise<void>;
}

/**
 * Requests share one epoch per cache, so every result still in flight can be
 * matched to the column that asked for it. An epoch is only valid while the
 * effect that owns it is mounted: replacing the cache (another book, or a new
 * data source) or unmounting the reader makes its results a no-op instead of a
 * write into a column that no longer shows that book.
 */
interface PageLoadEpoch {
  cache: ReaderPageCache;
  inFlight: Set<string>;
}

function seededEntries(cache: ReaderPageCache): ReadonlyMap<string, ReaderPageEntry> {
  const entries = new Map<string, ReaderPageEntry>();
  for (const [pageId, page] of cache.snapshot()) {
    entries.set(pageId, { status: "ready", page });
  }
  return entries;
}

/**
 * Per-page loading state for continuous scroll.
 *
 * A page starts absent (an unloaded placeholder), becomes `loading` when it is
 * requested, and ends `ready` or `error`. `loadPage` is idempotent: repeated
 * requests while a page is in flight or already cached do not refetch it, so
 * the active-page effect and the near-viewport observer can both ask freely.
 */
export function useReaderPages(
  dataSource: ReaderDataSource,
  bookId: string,
): ReaderPagesState {
  const cache = useMemo(
    () => readerPageCacheFor(dataSource, bookId),
    [dataSource, bookId],
  );
  const [entries, setEntries] = useState<ReadonlyMap<string, ReaderPageEntry>>(
    () => seededEntries(cache),
  );
  const epoch = useMemo<PageLoadEpoch>(
    () => ({ cache, inFlight: new Set<string>() }),
    [cache],
  );
  // The epoch whose results this hook still applies: the one its effect owns.
  // `null` while no effect owns it, which keeps an unmounted reader's late
  // pages inert. Validity lives here rather than on the epoch because the same
  // memoized epoch is mounted again after StrictMode's simulated unmount, and
  // a reader that came back has to apply its results again.
  const liveEpochRef = useRef<PageLoadEpoch | null>(null);

  useEffect(() => {
    liveEpochRef.current = epoch;
    // Page state from the previous book must not leak into the new column.
    // Pages the new column already asked for keep their spinner: child effects
    // run before this one, so their requests are already registered here.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setEntries(() => {
      const next = new Map(seededEntries(epoch.cache));
      for (const pageId of epoch.inFlight) {
        if (!next.has(pageId)) next.set(pageId, { status: "loading" });
      }
      return next;
    });
    return () => {
      // Unmounted, or pointed at a different cache: results that arrive while
      // no effect owns this epoch are dropped. The in-flight markers stay, so
      // a remount reattaches to the requests that are still running.
      liveEpochRef.current = null;
    };
  }, [epoch]);

  const loadPage = useCallback(
    (pageId: string) => {
      // Requests are registered whether or not the epoch is mounted yet: page
      // sections ask from their own effects, which StrictMode runs before this
      // hook's effect for the same commit, and the page cache already shares
      // one request per page. Only state writes are held back, so a request
      // that outlives its reader can never update React.
      const live = liveEpochRef.current === epoch;
      const cached = cache.get(pageId);
      if (cached) {
        if (!live) return;
        setEntries((previous) => {
          const current = previous.get(pageId);
          if (current?.status === "ready" && current.page === cached) return previous;
          const next = new Map(previous);
          next.set(pageId, { status: "ready", page: cached });
          return next;
        });
        return;
      }
      if (epoch.inFlight.has(pageId)) return;
      epoch.inFlight.add(pageId);
      if (live) {
        setEntries((previous) => {
          if (previous.get(pageId)?.status === "loading") return previous;
          const next = new Map(previous);
          next.set(pageId, { status: "loading" });
          return next;
        });
      }
      cache
        .load(pageId)
        .then((page) => {
          if (liveEpochRef.current !== epoch) return;
          setEntries((previous) => {
            const next = new Map(previous);
            // The reflow may have replaced this page while it was loading.
            next.set(pageId, { status: "ready", page: cache.get(pageId) ?? page });
            return next;
          });
        })
        .catch(() => {
          if (liveEpochRef.current !== epoch) return;
          setEntries((previous) => {
            const next = new Map(previous);
            next.set(pageId, { status: "error" });
            return next;
          });
        })
        .finally(() => {
          // The request's own epoch: a page from the previous book must not
          // clear the marker for the new book's request to the same id.
          epoch.inFlight.delete(pageId);
        });
    },
    [cache, epoch],
  );

  const loadReflow = useCallback(
    async (pageId: string, signal: AbortSignal) => {
      const page = await cache.loadReflow(pageId, signal);
      if (liveEpochRef.current !== epoch) return;
      setEntries((previous) => new Map(previous).set(pageId, { status: "ready", page }));
    },
    [cache, epoch],
  );

  return { entries, loadPage, loadReflow };
}
