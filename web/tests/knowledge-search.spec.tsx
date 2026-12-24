// MIT-licensed project file (not derived from DeepTutor sources).
import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  CatalogQuery,
  KnowledgeCatalog,
} from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import {
  useDebouncedSearch,
  useKnowledgeCatalog,
} from "@/features/ui-layout/tm/knowledge/useKnowledgeCatalog";

import { rawCatalog, rawLibrary } from "./knowledge-fixtures";

const response = rawCatalog({
  total: 1,
  libraries: [rawLibrary({ book_count: 1 })],
});

function useHarness() {
  const search = useDebouncedSearch();
  const query = new CatalogQuery({ search: search.term });
  const catalog = useKnowledgeCatalog(query, { isAdmin: false });
  return { search, catalog };
}

async function flush() {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("knowledge search", () => {
  it("debounces typing into one request and clears at once", async () => {
    vi.useFakeTimers();
    const list = vi
      .spyOn(KnowledgeCatalogClient, "list")
      .mockResolvedValue(response);
    const { result } = renderHook(() => useHarness());
    await flush();
    expect(list).toHaveBeenCalledTimes(1);

    act(() => {
      result.current.search.update("l");
      result.current.search.update("li");
      result.current.search.update("lin");
    });
    act(() => {
      vi.advanceTimersByTime(249);
    });
    expect(list).toHaveBeenCalledTimes(1);

    await act(async () => {
      vi.advanceTimersByTime(1);
      await Promise.resolve();
    });
    await flush();
    expect(list).toHaveBeenCalledTimes(2);
    const searchCall = list.mock.calls.at(-1)?.[0];
    expect(searchCall?.params().get("q")).toBe("lin");

    act(() => {
      result.current.search.clear();
    });
    await flush();
    expect(list).toHaveBeenCalledTimes(3);
    const clearCall = list.mock.calls.at(-1)?.[0];
    expect(clearCall?.params().get("q")).toBeNull();
    expect(clearCall?.params().get("offset")).toBeNull();
  });

  it("aborts the previous request when the term changes", async () => {
    const pending = new Promise<never>(() => {});
    const list = vi
      .spyOn(KnowledgeCatalogClient, "list")
      .mockImplementation((query) =>
        query.search ? Promise.resolve(response) : pending,
      );
    const { result } = renderHook(() => useHarness());
    await flush();
    expect(list).toHaveBeenCalledTimes(1);
    const firstSignal = list.mock.calls[0][1];
    expect(firstSignal?.aborted).toBe(false);

    act(() => {
      result.current.search.update("linear");
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 270));
    });
    await flush();

    expect(firstSignal?.aborted).toBe(true);
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("keeps the discipline and tab in the query while the search changes", () => {
    const query = new CatalogQuery({
      kbId: "admin:kb:textbooks",
      search: "linear",
      discipline: "math",
    });
    expect(query.params().get("kb")).toBe("admin:kb:textbooks");
    expect(query.params().get("discipline")).toBe("math");

    const all = query.withTab(null);
    expect(all.params().get("kb")).toBeNull();
    expect(all.offset).toBe(0);
  });

  it("keeps the old rows while a silent refresh is in flight", async () => {
    const list = vi
      .spyOn(KnowledgeCatalogClient, "list")
      .mockResolvedValue(response);
    const { result } = renderHook(() => useHarness());
    await flush();
    expect(result.current.catalog.catalog).toBeInstanceOf(KnowledgeCatalog);
    expect(result.current.catalog.catalog?.items).toHaveLength(0);

    await act(async () => {
      await result.current.catalog.refresh({ silent: true });
    });
    expect(result.current.catalog.status).toBe("ready");
    expect(result.current.catalog.catalog?.total).toBe(1);
  });
});
