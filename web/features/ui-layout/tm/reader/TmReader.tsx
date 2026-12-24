// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useMemo, useRef } from "react";
import { useParams, useRouter, useSearchParams } from "next/navigation";

import { useAuthStatus } from "@/hooks/useAuthStatus";
import { readerPageRoute } from "@/lib/learning-routes";
import {
  createThrottledCallback,
  createReaderDataSource,
  LocalReaderPositionStore,
  READER_SOURCE_PARAM,
  type ThrottledCallback,
} from "@/lib/reader";
import { ReaderScreen } from "./ReaderScreen";

function decodeRouteParam(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

/**
 * Route glue for `/learning/reader/[bookId]`: it reads the book/page/source
 * from the URL, chooses the adapter, and keeps same-app page changes in the
 * address bar. The reader itself remains unaware of Next's router.
 */
export function TmReader() {
  const { bookId: rawBookId } = useParams<{ bookId: string }>();
  const search = useSearchParams();
  const router = useRouter();
  const { userId } = useAuthStatus();
  const pageUrlSync = useRef<ThrottledCallback<string> | null>(null);
  const bookId = rawBookId ? decodeRouteParam(rawBookId) : "";
  const pageId = search.get("page");
  const source = search.get(READER_SOURCE_PARAM);
  // A plain book link (the catalogue's "Read" entry) resumes where the learner
  // stopped; an explicit `?page=` always wins, so a shared or cited page is
  // never displaced by local state. Auth resolves after mount, so the
  // remembered page can change once; the screen follows it like any other
  // requested page.
  const rememberedPageId = useMemo(
    () =>
      pageId?.trim()
        ? null
        : new LocalReaderPositionStore().load(userId, bookId),
    [bookId, pageId, userId],
  );
  const initialPageId = pageId?.trim() || rememberedPageId;
  // Keep the adapter stable while the page query changes on every turn.
  const dataSource = useMemo(
    () =>
      createReaderDataSource(
        { get: (key) => (key === READER_SOURCE_PARAM ? source : null) },
        bookId,
      ),
    [bookId, source],
  );

  // Continuous scrolling changes the current page across a few callbacks in a
  // row; write the address bar at most every 250ms, keeping the latest page.
  useEffect(() => {
    const sync = createThrottledCallback<string>((nextPageId) => {
      const href = readerPageRoute(bookId, nextPageId, { source });
      if (typeof window !== "undefined") {
        // The reader already has the page on screen. A router navigation would
        // ask Next to render the route again just to change ?page=, and any
        // suspension/remount there drops decoded page images (their endpoint
        // is no-store). Next syncs history.replaceState into useSearchParams
        // without a route render, which is exactly what this URL mirror needs.
        window.history.replaceState(window.history.state, "", href);
        return;
      }
      router.replace(href, { scroll: false });
    }, 250);
    pageUrlSync.current = sync;
    return () => {
      sync.cancel();
      pageUrlSync.current = null;
    };
  }, [bookId, router, source]);

  return (
    <ReaderScreen
      bookId={bookId}
      dataSource={dataSource}
      initialPageId={initialPageId}
      userId={userId}
      onBack={() => router.back()}
      onPageChange={(nextPageId) => pageUrlSync.current?.push(nextPageId)}
    />
  );
}
