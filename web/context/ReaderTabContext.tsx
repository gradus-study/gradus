// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

/**
 * Bridges in-message knowledge-base citations to the shared viewer panel.
 *
 * The same shape as `GeogebraTabContext`: a citation calls `open(target)`, the
 * chat page registers the viewer's imperative `openReaderTab` here, and a web
 * citation calls `openWeb(url)` to land in the panel's web tab. On phones the
 * bridge navigates to the full-screen reader instead of opening the side
 * panel.
 */

import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useMemo,
  useRef,
} from "react";

import type { ReaderTabTarget } from "@/lib/reader";

export interface ReaderTabController {
  /** True when a mounted viewer accepted the target; false keeps the link default. */
  open(target: ReaderTabTarget): boolean;
  /** True when a mounted viewer opened the URL; false keeps the link default. */
  openWeb(url: string): boolean;
  /** A handler returns false when it cannot open the target in the panel. */
  setOpenHandler(
    handler: ((target: ReaderTabTarget) => boolean | void) | null,
  ): void;
  /** A handler returns false when it cannot open the URL in the panel. */
  setWebOpenHandler(handler: ((url: string) => boolean) | null): void;
}

const ReaderTabCtx = createContext<ReaderTabController | null>(null);

export function ReaderTabProvider({ children }: { children: ReactNode }) {
  const handlerRef = useRef<
    ((target: ReaderTabTarget) => boolean | void) | null
  >(null);
  const webHandlerRef = useRef<((url: string) => boolean) | null>(null);

  const open = useCallback((target: ReaderTabTarget) => {
    const handler = handlerRef.current;
    if (!handler) return false;
    // A handler that returns nothing opened the target; one that returns
    // false declined, and the marker keeps its own destination.
    return handler(target) !== false;
  }, []);

  const openWeb = useCallback((url: string) => {
    const handler = webHandlerRef.current;
    if (!handler) return false;
    return handler(url);
  }, []);

  const setOpenHandler = useCallback(
    (handler: ((target: ReaderTabTarget) => boolean | void) | null) => {
      handlerRef.current = handler;
    },
    [],
  );

  const setWebOpenHandler = useCallback(
    (handler: ((url: string) => boolean) | null) => {
      webHandlerRef.current = handler;
    },
    [],
  );

  const controller = useMemo<ReaderTabController>(
    () => ({ open, openWeb, setOpenHandler, setWebOpenHandler }),
    [open, openWeb, setOpenHandler, setWebOpenHandler],
  );

  return <ReaderTabCtx.Provider value={controller}>{children}</ReaderTabCtx.Provider>;
}

/** Null outside the chat shell; callers then keep the citation link's default. */
export function useReaderTabOpener(): ReaderTabController | null {
  return useContext(ReaderTabCtx);
}
