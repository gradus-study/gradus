// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect } from "react";

import type { CatalogLibrary } from "./catalog-model";

export const CATALOG_POLL_MS = 10_000;

/**
 * Recognition has no push channel, so the catalogue is re-read while any
 * library still has work queued or running. A hidden tab stops the timer and
 * refreshes once when it comes back. The OCR queue rides the same tick
 * instead of running a second timer.
 */
export function useCatalogPolling({
  libraries,
  refresh,
  refreshQueue,
  queuePending = false,
  selectedUnavailable = false,
  intervalMs = CATALOG_POLL_MS,
}: {
  libraries: readonly CatalogLibrary[];
  refresh: () => void;
  /** Re-reads the OCR queue rows still pending on the current tab. */
  refreshQueue?: () => void;
  /**
   * Queue work on the current tab that is not settled yet: a queued or
   * running row, or a catalogue row whose queue row has already finished
   * while the catalogue still disagrees. Either keeps the timer alive.
   */
  queuePending?: boolean;
  /** Keep the selected library's catalogue retrying while it is unavailable. */
  selectedUnavailable?: boolean;
  intervalMs?: number;
}) {
  const active =
    queuePending ||
    selectedUnavailable ||
    libraries.some(
      (library) => library.ocr.queued > 0 || library.ocr.running > 0,
    );

  useEffect(() => {
    if (!active) return;
    let timer: number | undefined;

    const stop = () => {
      if (timer === undefined) return;
      window.clearInterval(timer);
      timer = undefined;
    };
    const start = () => {
      if (timer !== undefined || document.hidden) return;
      timer = window.setInterval(() => {
        refresh();
        refreshQueue?.();
      }, intervalMs);
    };
    const onVisibility = () => {
      if (document.hidden) {
        stop();
        return;
      }
      // The queue hook refreshes itself, debounced, when the tab reappears.
      refresh();
      start();
    };

    start();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [active, intervalMs, refresh, refreshQueue]);
}
