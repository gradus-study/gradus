// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { KnowledgeCatalogClient, UnknownLibraryError } from "./catalog-api";
import {
  CatalogQuery,
  KnowledgeCatalog,
  type CatalogResponsePayload,
} from "./catalog-model";

export const SEARCH_DEBOUNCE_MS = 250;

type CatalogStatus = "idle" | "loading" | "ready" | "failed";

export interface KnowledgeCatalogState {
  status: CatalogStatus;
  catalog: KnowledgeCatalog | null;
  /** The query the current catalog snapshot answered. */
  snapshotQuery: CatalogQuery | null;
  loadingMore: boolean;
  /** A `?kb=` that the server answered with 404; the page falls back to all. */
  unknownLibrary: string | null;
}

export interface KnowledgeCatalogRefresh {
  (options?: { silent?: boolean }): Promise<KnowledgeCatalog | null>;
}

const INITIAL: KnowledgeCatalogState = {
  status: "idle",
  catalog: null,
  snapshotQuery: null,
  loadingMore: false,
  unknownLibrary: null,
};

/**
 * Search input and the term the list fetches. A cleared box asks at once;
 * typing waits 250 ms so a word is one request, not one per letter.
 */
export function useDebouncedSearch(delay = SEARCH_DEBOUNCE_MS) {
  const [input, setInput] = useState("");
  const [term, setTerm] = useState("");
  const timerRef = useRef<number | undefined>(undefined);

  const update = useCallback(
    (value: string) => {
      setInput(value);
      window.clearTimeout(timerRef.current);
      if (!value.trim()) {
        setTerm("");
        return;
      }
      timerRef.current = window.setTimeout(() => setTerm(value), delay);
    },
    [delay],
  );

  const clear = useCallback(() => {
    window.clearTimeout(timerRef.current);
    setInput("");
    setTerm("");
  }, []);

  useEffect(() => () => window.clearTimeout(timerRef.current), []);

  return { input, term, update, clear };
}

/**
 * The catalogue's list state: one request per effective query, the previous
 * rows kept during a silent refresh, append-only pagination, and a request
 * number that drops every response the page has already moved past.
 */
export function useKnowledgeCatalog(
  query: CatalogQuery,
  options: { isAdmin: boolean },
) {
  const { isAdmin } = options;
  const effectiveQuery = useMemo(
    () =>
      new CatalogQuery({
        kbId: query.kbId,
        search: query.search,
        discipline: query.discipline,
        limit: query.limit,
      }),
    [query.kbId, query.search, query.discipline, query.limit],
  );
  const effectiveRef = useRef(effectiveQuery);

  useEffect(() => {
    effectiveRef.current = effectiveQuery;
  }, [effectiveQuery]);

  const [state, setState] = useState<KnowledgeCatalogState>(INITIAL);
  const catalogRef = useRef<KnowledgeCatalog | null>(null);
  const sequenceRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);
  const loadingMoreRef = useRef(false);

  const request = useCallback(
    async (
      target: CatalogQuery,
      mode: "replace" | "append" | "refresh",
      silent = false,
    ): Promise<KnowledgeCatalog | null> => {
      const sequence = ++sequenceRef.current;
      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;

      if (mode === "replace" && !catalogRef.current && !silent) {
        setState((previous) => ({ ...previous, status: "loading" }));
      }
      if (mode === "append") {
        loadingMoreRef.current = true;
        setState((previous) => ({ ...previous, loadingMore: true }));
      }

      const accept = (
        response: CatalogResponsePayload,
        unknown: string | null,
        answered: CatalogQuery,
      ) => {
        const page = KnowledgeCatalog.fromResponse(response, { isAdmin });
        const next =
          mode === "append" && catalogRef.current
            ? catalogRef.current.appended(page)
            : page;
        if (sequence !== sequenceRef.current) return null;
        catalogRef.current = next;
        loadingMoreRef.current = false;
        setState({
          status: "ready",
          catalog: next,
          snapshotQuery: answered,
          loadingMore: false,
          unknownLibrary: unknown,
        });
        return next;
      };

      try {
        const response = await KnowledgeCatalogClient.list(
          target,
          controller.signal,
        );
        return accept(response, null, target);
      } catch (error) {
        if (controller.signal.aborted || sequence !== sequenceRef.current) {
          return null;
        }
        if (error instanceof UnknownLibraryError) {
          const fallbackQuery = target.withTab(null);
          try {
            const fallback = await KnowledgeCatalogClient.list(
              fallbackQuery,
              controller.signal,
            );
            return accept(fallback, error.reference, fallbackQuery);
          } catch (fallbackError) {
            if (
              controller.signal.aborted ||
              sequence !== sequenceRef.current
            ) {
              return null;
            }
            void fallbackError;
          }
        }
        loadingMoreRef.current = false;
        setState((previous) => ({
          ...previous,
          status: previous.catalog ? "ready" : "failed",
          loadingMore: false,
        }));
        return null;
      }
    },
    [isAdmin],
  );

  useEffect(() => {
    let cancelled = false;
    queueMicrotask(() => {
      if (!cancelled) void request(effectiveQuery, "replace");
    });
    return () => {
      cancelled = true;
      sequenceRef.current += 1;
      controllerRef.current?.abort();
    };
  }, [effectiveQuery, request]);

  const refresh = useCallback<KnowledgeCatalogRefresh>(
    async (refreshOptions) => {
      const target = effectiveRef.current;
      const shown = catalogRef.current?.items.length ?? 0;
      const limit = Math.min(200, Math.max(target.limit, shown));
      return request(
        target.withOffset(0).withLimit(limit),
        "refresh",
        refreshOptions?.silent ?? false,
      );
    },
    [request],
  );

  const loadMore = useCallback(async () => {
    const catalog = catalogRef.current;
    if (
      !catalog ||
      loadingMoreRef.current ||
      catalog.items.length >= catalog.total
    ) {
      return;
    }
    await request(
      effectiveRef.current.withOffset(catalog.items.length),
      "append",
    );
  }, [request]);

  return {
    ...state,
    refresh,
    loadMore,
  };
}
