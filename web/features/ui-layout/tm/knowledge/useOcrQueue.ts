// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { OcrQueueClient } from "@/features/knowledge/api/ocrQueue";

import { OcrQueueFile, OcrQueueIndex } from "./ocr-queue-model";

/** A load this recent is fresh enough; focus and visibility reuse it. */
export const OCR_QUEUE_REFRESH_MS = 30_000;
/** A library read this recent is reused when the page changes tab. */
export const OCR_QUEUE_CACHE_MS = 10_000;

export interface OcrQueueSource {
  kbId: string;
}

/**
 * The per-library OCR queue. Each KB is read once when it appears; a tab
 * switch reuses a read younger than `OCR_QUEUE_CACHE_MS`, so moving between
 * two libraries costs one request per library, not one per switch. While
 * work is queued or running, the shared poll tick asks only the libraries
 * that have pending rows and belong to the tab on screen; a library with no
 * pending row is no longer polled. A review or a server retry changes a row
 * with no queue activity, so the first look after the page comes back
 * re-reads once, at most once per `OCR_QUEUE_REFRESH_MS`.
 * Rows read for a KB the caller no longer asks about are dropped, so a page
 * that moved on never lists their pending rows.
 *
 * A library the catalogue still shows as queued or running is polled even
 * while its queue lists nothing pending: the queue row may simply not have
 * been written yet when the page read it.
 *
 * A batch a later read superseded still contributes the libraries that
 * answered and are on screen; the rest stay unfresh and are read again when
 * their tab returns.
 */
export function useOcrQueue(
  libraries: readonly OcrQueueSource[],
  pollKbIds: readonly string[] = [],
  catalogPendingKbIds: readonly string[] = [],
) {
  const [index, setIndex] = useState<OcrQueueIndex>(() => OcrQueueIndex.empty());
  const indexRef = useRef(index);
  const librariesRef = useRef(libraries);
  const pollRef = useRef(pollKbIds);
  const catalogPendingRef = useRef(catalogPendingKbIds);
  const aliveRef = useRef(true);
  const requestSeqRef = useRef(0);
  const lastLoadRef = useRef(0);
  const fetchedAtRef = useRef(new Map<string, number>());
  // The newest read sequence accepted for each library, so a slow batch that
  // loses the race to a later one never replaces newer rows.
  const acceptedReadRef = useRef(new Map<string, number>());
  // Rows already deleted on the server. A read that was in flight at delete
  // time still carries the row; drop it until a read without the row proves
  // the server queue and the index agree.
  const discardedRef = useRef(new Map<string, Set<string>>());

  useEffect(() => {
    indexRef.current = index;
  }, [index]);

  useEffect(() => {
    librariesRef.current = libraries;
  }, [libraries]);

  useEffect(() => {
    pollRef.current = pollKbIds;
  }, [pollKbIds]);

  useEffect(() => {
    catalogPendingRef.current = catalogPendingKbIds;
  }, [catalogPendingKbIds]);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      requestSeqRef.current += 1;
    };
  }, []);

  const load = useCallback(
    async (
      sources: readonly OcrQueueSource[],
      options: { force?: boolean; only?: ReadonlySet<string> } = {},
    ) => {
      const unique = new Map<string, OcrQueueSource>();
      for (const source of sources) unique.set(source.kbId, source);
      if (!unique.size) {
        // Nothing is on screen any more: a request still in flight must not
        // restore rows for a library the page has moved away from.
        requestSeqRef.current += 1;
        fetchedAtRef.current.clear();
        const empty = OcrQueueIndex.empty();
        if (indexRef.current.fingerprint === empty.fingerprint) return;
        indexRef.current = empty;
        setIndex(empty);
        return;
      }
      const now = Date.now();
      const due = [...unique.values()].filter((source) => {
        if (options.only && !options.only.has(source.kbId)) return false;
        return (
          options.force === true ||
          now - (fetchedAtRef.current.get(source.kbId) ?? 0) >=
            OCR_QUEUE_CACHE_MS
        );
      });
      const onScreen = new Set(unique.keys());
      if (!due.length) {
        // Everything is still cached: keep only the libraries on screen and
        // issue no request at all. A dropped library loses its cache stamp
        // with its rows, so coming back re-reads it instead of showing an
        // empty state until the cache window passes.
        for (const kbId of [...fetchedAtRef.current.keys()]) {
          if (!onScreen.has(kbId)) fetchedAtRef.current.delete(kbId);
        }
        const retained = indexRef.current.retained(onScreen);
        if (retained.fingerprint === indexRef.current.fingerprint) return;
        indexRef.current = retained;
        setIndex(retained);
        return;
      }
      lastLoadRef.current = now;
      const sequence = ++requestSeqRef.current;
      const reads = await Promise.all(
        due.map(async (source) => {
          try {
            const response = await OcrQueueClient.list(source.kbId);
            return {
              kbId: source.kbId,
              rows: OcrQueueFile.list(source.kbId, response),
            };
          } catch {
            return { kbId: source.kbId, rows: null };
          }
        }),
      );
      if (!aliveRef.current) return;
      // A tab switch may have superseded this batch. The reads that landed
      // for libraries still on screen are still good; the rest are dropped
      // without becoming fresh, so their tab reads them again.
      const stale = sequence !== requestSeqRef.current;
      const wanted = stale
        ? new Set(librariesRef.current.map((library) => library.kbId))
        : onScreen;
      // Rows dropped by this batch must not leave a fresh cache stamp behind:
      // the next visit has to read the library again.
      for (const kbId of [...fetchedAtRef.current.keys()]) {
        if (!wanted.has(kbId)) fetchedAtRef.current.delete(kbId);
      }
      const acceptedAt = Date.now();
      const updates: Array<readonly [string, readonly OcrQueueFile[]]> = [];
      for (const read of reads) {
        if (!wanted.has(read.kbId)) continue;
        if ((acceptedReadRef.current.get(read.kbId) ?? 0) > sequence) continue;
        if (read.rows === null) {
          // A failed read is not fresh: the next look retries it.
          fetchedAtRef.current.delete(read.kbId);
          updates.push([read.kbId, indexRef.current.entries(read.kbId)]);
          continue;
        }
        const discarded = discardedRef.current.get(read.kbId);
        let rows = read.rows;
        if (discarded) {
          const present = new Set(read.rows.map((row) => row.fileId));
          for (const fileId of [...discarded]) {
            if (!present.has(fileId)) discarded.delete(fileId);
          }
          if (!discarded.size) discardedRef.current.delete(read.kbId);
          rows = read.rows.filter((row) => !discarded.has(row.fileId));
        }
        acceptedReadRef.current.set(read.kbId, sequence);
        fetchedAtRef.current.set(read.kbId, acceptedAt);
        updates.push([read.kbId, rows]);
      }
      const next = indexRef.current.retained(wanted).merged(updates);
      if (next.fingerprint === indexRef.current.fingerprint) return;
      indexRef.current = next;
      setIndex(next);
    },
    [],
  );

  const libraryKey = useMemo(
    () => libraries.map((library) => library.kbId).join("\u0001"),
    [libraries],
  );

  useEffect(() => {
    void load(libraries);
    // The key stands in for the array: the catalogue re-creates its library
    // list after every poll, which must not trigger another round of reads.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [libraryKey, load]);

  /**
   * Re-read the libraries on screen, plus `kbId` when the caller just put a
   * file into a library no tab has shown yet (an upload from the
   * all-libraries view).
   */
  const refresh = useCallback((kbId?: string | null) => {
    const sources = [...librariesRef.current];
    if (kbId && !sources.some((source) => source.kbId === kbId)) {
      sources.push({ kbId });
    }
    if (sources.length) void load(sources, { force: true });
  }, [load]);

  /**
   * Drop a row the server has already deleted, before the follow-up read.
   * The tombstone keeps an in-flight response from bringing it back; a later
   * read that no longer contains the row removes the tombstone.
   */
  const discard = useCallback((kbId: string, fileId: string) => {
    const forgotten =
      discardedRef.current.get(kbId) ?? new Set<string>();
    forgotten.add(fileId);
    discardedRef.current.set(kbId, forgotten);
    const next = indexRef.current.without(kbId, fileId);
    if (next.fingerprint === indexRef.current.fingerprint) return;
    indexRef.current = next;
    setIndex(next);
  }, []);

  /**
   * The poll tick: re-read the libraries that still have pending rows on the
   * tab on screen, plus the ones the catalogue still reports as queued or
   * running even though the queue lists no row yet. Once neither shows
   * pending work a library drops out of the next tick, so a quiet library
   * stops costing requests.
   */
  const poll = useCallback(() => {
    const allowed = new Set(pollRef.current);
    if (!allowed.size) return;
    const catalogPending = new Set(catalogPendingRef.current);
    const pending = new Set(
      librariesRef.current
        .filter((source) => allowed.has(source.kbId))
        .filter(
          (source) =>
            catalogPending.has(source.kbId) ||
            indexRef.current.entries(source.kbId).some((row) => row.pending),
        )
        .map((source) => source.kbId),
    );
    if (pending.size) {
      void load(librariesRef.current, { force: true, only: pending });
    }
  }, [load]);

  /** Whether a library on the current tab still has queued or running work. */
  const polling = useMemo(() => {
    const allowed = new Set(pollKbIds);
    return (
      catalogPendingKbIds.some((kbId) => allowed.has(kbId)) ||
      [...allowed].some((kbId) =>
        index.entries(kbId).some((row) => row.pending),
      )
    );
  }, [index, pollKbIds, catalogPendingKbIds]);

  useEffect(() => {
    const refreshIfStale = () => {
      if (Date.now() - lastLoadRef.current < OCR_QUEUE_REFRESH_MS) return;
      refresh();
    };
    const onVisibility = () => {
      if (!document.hidden) refreshIfStale();
    };
    window.addEventListener("focus", refreshIfStale);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.removeEventListener("focus", refreshIfStale);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [refresh]);

  return { index, refresh, poll, polling, discard };
}
