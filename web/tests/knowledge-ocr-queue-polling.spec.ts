// MIT-licensed project file (not derived from DeepTutor sources).
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { KnowledgeCatalog } from "@/features/ui-layout/tm/knowledge/catalog-model";
import { useCatalogPolling } from "@/features/ui-layout/tm/knowledge/useCatalogPolling";
import {
  OCR_QUEUE_CACHE_MS,
  OCR_QUEUE_REFRESH_MS,
  useOcrQueue,
} from "@/features/ui-layout/tm/knowledge/useOcrQueue";

import {
  rawBook,
  rawCatalog,
  rawLibrary,
  rawQueueFile,
} from "./knowledge-fixtures";

const client = vi.hoisted(() => ({ list: vi.fn() }));
vi.mock("@/features/knowledge/api/ocrQueue", () => ({
  OcrQueueClient: client,
}));

const LIBRARIES = [
  { kbId: "admin:kb:one" },
  { kbId: "admin:kb:two" },
];

type QueueState =
  | "queued"
  | "ocr_running"
  | "ingested"
  | "failed_or_manual"
  | "excluded";

function response(state: QueueState) {
  return { files: [rawQueueFile({ state })] };
}

function libraries(ocr: { queued?: number; running?: number }) {
  return KnowledgeCatalog.fromResponse(
    rawCatalog({
      libraries: [rawLibrary({ ocr, book_count: 1 })],
    }),
    { isAdmin: false },
  ).libraries;
}

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function setHidden(hidden: boolean) {
  Object.defineProperty(document, "hidden", {
    configurable: true,
    value: hidden,
  });
  document.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  vi.useFakeTimers();
  client.list.mockReset();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  setHidden(false);
});

describe("useOcrQueue", () => {
  it("reads each given KB once on mount", async () => {
    client.list.mockResolvedValue(response("ingested"));
    renderHook(() => useOcrQueue(LIBRARIES));

    await advance(0);
    expect(client.list.mock.calls.map(([kbRef]) => kbRef)).toEqual([
      "admin:kb:one",
      "admin:kb:two",
    ]);
  });

  it("drops rows for a library that left the sources", async () => {
    client.list.mockImplementation((kbRef: string) =>
      Promise.resolve({
        files: [
          rawQueueFile({
            file_id: `${kbRef}-row`,
            name: `${kbRef}.pdf`,
            state: "queued",
          }),
        ],
      }),
    );
    const { result, rerender } = renderHook(
      ({ sources }: { sources: readonly { kbId: string }[] }) =>
        useOcrQueue(sources),
      { initialProps: { sources: LIBRARIES } },
    );

    await advance(0);
    expect(result.current.index.entries("admin:kb:one")).toHaveLength(1);
    expect(result.current.index.entries("admin:kb:two")).toHaveLength(1);

    rerender({ sources: [LIBRARIES[1]] });
    await advance(0);

    expect(result.current.index.entries("admin:kb:one")).toHaveLength(0);
    expect(result.current.index.entries("admin:kb:two")).toHaveLength(1);
  });

  it("re-reads a library that left and came back inside the cache window", async () => {
    client.list.mockImplementation((kbRef: string) =>
      Promise.resolve({
        files: [
          rawQueueFile({
            file_id: `${kbRef}-row`,
            name: `${kbRef}.pdf`,
            state: "queued",
          }),
        ],
      }),
    );
    const { result, rerender } = renderHook(
      ({ sources }: { sources: readonly { kbId: string }[] }) =>
        useOcrQueue(sources),
      { initialProps: { sources: [LIBRARIES[0]] } },
    );

    await advance(0);
    expect(result.current.index.entries("admin:kb:one")).toHaveLength(1);

    await advance(1_000);
    rerender({ sources: [LIBRARIES[1]] });
    await advance(0);
    expect(result.current.index.entries("admin:kb:one")).toHaveLength(0);
    expect(result.current.index.entries("admin:kb:two")).toHaveLength(1);

    // The first library's rows were dropped, so its old cache stamp must go
    // with them: switching back inside OCR_QUEUE_CACHE_MS reads it again.
    await advance(1_000);
    rerender({ sources: [LIBRARIES[0]] });
    await advance(0);
    expect(client.list.mock.calls.map(([kbRef]) => kbRef)).toEqual([
      "admin:kb:one",
      "admin:kb:two",
      "admin:kb:one",
    ]);
    expect(result.current.index.entries("admin:kb:one")).toHaveLength(1);
  });

  it("clears the queue when no library is on screen", async () => {
    client.list.mockResolvedValue(response("queued"));
    const { result, rerender } = renderHook(
      ({ sources }: { sources: readonly { kbId: string }[] }) =>
        useOcrQueue(sources),
      { initialProps: { sources: [LIBRARIES[0]] } },
    );

    await advance(0);
    expect(result.current.index.hasPending).toBe(true);

    rerender({ sources: [] });
    await advance(0);

    expect(result.current.index.all()).toHaveLength(0);
    expect(result.current.index.hasPending).toBe(false);
  });

  it("keeps the previous state when a request fails", async () => {
    client.list.mockResolvedValueOnce(response("queued"));
    const { result } = renderHook(() => useOcrQueue([LIBRARIES[0]]));

    await advance(0);
    expect(result.current.index.entries("admin:kb:one")).toHaveLength(1);

    client.list.mockRejectedValueOnce(new Error("offline"));
    act(() => result.current.refresh());
    await advance(0);

    const rows = result.current.index.entries("admin:kb:one");
    expect(rows).toHaveLength(1);
    expect(rows[0].state).toBe("queued");
  });

  it("keeps a discarded row out of a stale read until a clean read clears the tombstone", async () => {
    const failed = rawQueueFile({
      file_id: "row-failed",
      name: "failed.pdf",
      state: "failed_or_manual",
    });
    client.list.mockResolvedValueOnce({ files: [failed] });
    const { result } = renderHook(() => useOcrQueue([LIBRARIES[0]]));

    await advance(0);
    expect(result.current.index.entries(LIBRARIES[0].kbId)).toHaveLength(1);

    act(() => result.current.discard(LIBRARIES[0].kbId, "row-failed"));
    expect(result.current.index.entries(LIBRARIES[0].kbId)).toHaveLength(0);

    // A read that was in flight at delete time still carries the row. The
    // tombstone keeps it out of the index.
    client.list.mockResolvedValueOnce({ files: [failed] });
    act(() => result.current.refresh());
    await advance(0);
    expect(result.current.index.entries(LIBRARIES[0].kbId)).toHaveLength(0);

    // A read without the row proves the server queue and the index agree;
    // the tombstone goes away.
    client.list.mockResolvedValueOnce({ files: [] });
    act(() => result.current.refresh());
    await advance(0);
    expect(result.current.index.entries(LIBRARIES[0].kbId)).toHaveLength(0);

    // The same id can come back (a new upload into the same KB): it is no
    // longer filtered.
    client.list.mockResolvedValueOnce({
      files: [
        rawQueueFile({
          file_id: "row-failed",
          name: "failed.pdf",
          state: "queued",
        }),
      ],
    });
    act(() => result.current.refresh());
    await advance(0);
    expect(result.current.index.entries(LIBRARIES[0].kbId)).toHaveLength(1);
  });

  it("re-reads on focus even with nothing queued, at most once per 30 s", async () => {
    client.list.mockResolvedValue(response("ingested"));
    renderHook(() => useOcrQueue([LIBRARIES[0]]));

    await advance(0);
    expect(client.list).toHaveBeenCalledTimes(1);

    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    await advance(0);
    expect(client.list).toHaveBeenCalledTimes(1);

    await advance(OCR_QUEUE_REFRESH_MS);
    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    await advance(0);
    expect(client.list).toHaveBeenCalledTimes(2);

    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    await advance(0);
    expect(client.list).toHaveBeenCalledTimes(2);
  });

  it("re-reads when the tab becomes visible again", async () => {
    client.list.mockResolvedValue(response("ingested"));
    renderHook(() => useOcrQueue([LIBRARIES[0]]));

    await advance(0);
    act(() => setHidden(true));
    await advance(OCR_QUEUE_REFRESH_MS);
    expect(client.list).toHaveBeenCalledTimes(1);

    act(() => setHidden(false));
    await advance(0);
    expect(client.list).toHaveBeenCalledTimes(2);
  });

  it("reuses a cached library across tab switches and polls only pending rows", async () => {
    client.list.mockImplementation((kbRef: string) =>
      Promise.resolve({
        files:
          kbRef === "admin:kb:one"
            ? [
                rawQueueFile({
                  file_id: "one-row",
                  name: "one.pdf",
                  state: "queued",
                }),
              ]
            : [],
      }),
    );
    const catalogueRefresh = vi.fn();
    type Props = {
      sources: readonly { kbId: string }[];
      poll: readonly string[];
    };
    const { rerender } = renderHook(
      ({ sources, poll }: Props) => {
        const queue = useOcrQueue(sources, poll);
        useCatalogPolling({
          libraries: [],
          refresh: catalogueRefresh,
          refreshQueue: queue.poll,
          queuePending: queue.polling,
        });
        return queue;
      },
      { initialProps: { sources: [LIBRARIES[0]], poll: [LIBRARIES[0].kbId] } },
    );

    await advance(0);
    expect(client.list.mock.calls.map(([kbRef]) => kbRef)).toEqual([
      "admin:kb:one",
    ]);

    // First tab switch: only the new library is read; the first is cached.
    rerender({ sources: LIBRARIES, poll: [LIBRARIES[1].kbId] });
    await advance(0);
    expect(client.list.mock.calls.map(([kbRef]) => kbRef)).toEqual([
      "admin:kb:one",
      "admin:kb:two",
    ]);

    // Second switch, back to the first tab: a cache hit, no request.
    rerender({ sources: LIBRARIES, poll: [LIBRARIES[0].kbId] });
    await advance(0);
    expect(client.list).toHaveBeenCalledTimes(2);

    // The tab on screen has one pending library, so the tick re-reads it and
    // never touches the quiet library.
    await advance(OCR_QUEUE_CACHE_MS);
    expect(client.list.mock.calls.map(([kbRef]) => kbRef)).toEqual([
      "admin:kb:one",
      "admin:kb:two",
      "admin:kb:one",
    ]);

    // "All libraries" puts both on screen; the quiet one still costs nothing.
    rerender({
      sources: LIBRARIES,
      poll: LIBRARIES.map((library) => library.kbId),
    });
    await advance(0);
    expect(client.list).toHaveBeenCalledTimes(3);

    // Its row is finished now; the next ticks issue no request at all.
    client.list.mockResolvedValue({
      files: [rawQueueFile({ state: "ingested" })],
    });
    await advance(10_000);
    expect(client.list).toHaveBeenCalledTimes(4);
    await advance(30_000);
    expect(client.list).toHaveBeenCalledTimes(4);
  });

  it("keeps the reads that landed when a tab switch makes the batch stale", async () => {
    type Read = {
      kbId: string;
      resolve: (value: { files: ReturnType<typeof rawQueueFile>[] }) => void;
    };
    const reads: Read[] = [];
    client.list.mockImplementation(
      (kbId: string) =>
        new Promise((resolve) => {
          reads.push({ kbId, resolve });
        }),
    );
    const { result, rerender } = renderHook(
      ({ sources }: { sources: readonly { kbId: string }[] }) =>
        useOcrQueue(sources),
      { initialProps: { sources: LIBRARIES } },
    );

    await advance(0);
    expect(reads.map((read) => read.kbId)).toEqual([
      "admin:kb:one",
      "admin:kb:two",
    ]);

    // The page moves to the second tab while the mount batch is in flight.
    rerender({ sources: [LIBRARIES[1]] });
    await advance(0);
    expect(reads.map((read) => read.kbId)).toEqual([
      "admin:kb:one",
      "admin:kb:two",
      "admin:kb:two",
    ]);

    // Both mount reads answer, but only the library still on screen keeps its
    // row; the other is dropped without counting as fresh.
    await act(async () => {
      reads[0].resolve({
        files: [
          rawQueueFile({ file_id: "one-row", name: "one.pdf", state: "queued" }),
        ],
      });
      reads[1].resolve({
        files: [
          rawQueueFile({ file_id: "two-row", name: "two.pdf", state: "queued" }),
        ],
      });
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.index.entries("admin:kb:one")).toHaveLength(0);
    expect(result.current.index.entries("admin:kb:two")).toHaveLength(1);

    // Going back reads the dropped library again; the one that answered for
    // the tab on screen is still fresh.
    rerender({ sources: LIBRARIES });
    await advance(0);
    expect(reads.map((read) => read.kbId).slice(3)).toEqual(["admin:kb:one"]);

    await act(async () => {
      reads[2].resolve({ files: [] });
      reads[3].resolve({
        files: [
          rawQueueFile({ file_id: "one-row", name: "one.pdf", state: "queued" }),
        ],
      });
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.index.entries("admin:kb:one")).toHaveLength(1);
  });

  it("discovers a library the catalogue calls recognising before its queue lists a row", async () => {
    // The queue index is empty every time; only the catalogue knows work is
    // still running. The tick must keep asking until the catalogue is quiet.
    client.list.mockResolvedValue({ files: [] });
    const catalogueRefresh = vi.fn();
    const { rerender } = renderHook(
      ({ pending }: { pending: readonly string[] }) => {
        const queue = useOcrQueue(
          [LIBRARIES[0]],
          [LIBRARIES[0].kbId],
          pending,
        );
        useCatalogPolling({
          libraries: [],
          refresh: catalogueRefresh,
          refreshQueue: queue.poll,
          queuePending: queue.polling,
        });
        return queue;
      },
      { initialProps: { pending: [LIBRARIES[0].kbId] } },
    );

    await advance(0);
    expect(client.list).toHaveBeenCalledTimes(1);

    await advance(10_000);
    expect(client.list).toHaveBeenCalledTimes(2);
    expect(catalogueRefresh).toHaveBeenCalledTimes(1);
    await advance(10_000);
    expect(client.list).toHaveBeenCalledTimes(3);

    // The catalogue finished: neither the index nor the catalogue shows
    // pending work, so the timer stops.
    rerender({ pending: [] });
    await advance(0);
    await advance(30_000);
    expect(client.list).toHaveBeenCalledTimes(3);
  });
});

describe("catalogue pending discovery", () => {
  it("names the shown libraries whose rows or aggregates are queued or running", () => {
    const page = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [
          rawBook({ ocr: { state: "running" } }),
          rawBook({
            book_id: "book-2",
            document_key: "books/second.pdf",
            file_name: "second.pdf",
            title: "Second Book",
            ocr: { state: "done" },
          }),
        ],
        libraries: [
          rawLibrary({ book_count: 2 }),
          rawLibrary({ kb_id: "admin:kb:quiet", name: "Quiet" }),
        ],
      }),
      { isAdmin: false },
    );

    expect(page.ocrPendingKbIds(["admin:kb:textbooks"])).toEqual([
      "admin:kb:textbooks",
    ]);
    expect(page.ocrPendingKbIds(["admin:kb:quiet"])).toEqual([]);
    expect(page.ocrPendingKbIds([])).toEqual([]);
  });

  it("uses the library aggregate when the rows on the page are already done", () => {
    const page = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [rawBook({ ocr: { state: "done" } })],
        libraries: [rawLibrary({ book_count: 3, ocr: { queued: 1 } })],
      }),
      { isAdmin: false },
    );

    expect(page.ocrPendingKbIds(["admin:kb:textbooks"])).toEqual([
      "admin:kb:textbooks",
    ]);
  });

  it("names a library whose catalogue row is stale against an ingested queue row", () => {
    const page = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [
          rawBook({ book_id: "stale-failed", ocr: { state: "failed" } }),
          rawBook({
            book_id: "stale-running",
            document_key: "books/second.pdf",
            file_name: "second.pdf",
            ocr: { state: "running" },
          }),
        ],
        libraries: [rawLibrary({ book_count: 2 })],
      }),
      { isAdmin: false },
    );
    const ingested = new Set(["stale-failed", "stale-running"]);
    const lookup = (_kbId: string, book: { bookId: string }) =>
      ingested.has(book.bookId) ? ("ingested" as const) : null;

    expect(page.ocrUnsettledKbIds(["admin:kb:textbooks"], lookup)).toEqual([
      "admin:kb:textbooks",
    ]);
    expect(page.ocrUnsettledKbIds(["admin:kb:quiet"], lookup)).toEqual([]);
    expect(page.ocrUnsettledKbIds([], lookup)).toEqual([]);
    // A queue row that matches the catalogue's failure is not a disagreement.
    expect(
      page.ocrUnsettledKbIds(["admin:kb:textbooks"], () => "failed_or_manual"),
    ).toEqual([]);
  });
});

describe("the shared knowledge poll", () => {
  it("drives the catalogue and the OCR queue from one interval", async () => {
    const setInterval = vi.spyOn(window, "setInterval");
    client.list.mockResolvedValue(response("queued"));
    const catalogueRefresh = vi.fn();

    const view = renderHook(() => {
      const queue = useOcrQueue([LIBRARIES[0]], [LIBRARIES[0].kbId]);
      useCatalogPolling({
        libraries: [],
        refresh: catalogueRefresh,
        refreshQueue: queue.poll,
        queuePending: queue.polling,
      });
      return queue;
    });

    await advance(0);
    expect(client.list).toHaveBeenCalledTimes(1);
    expect(setInterval).toHaveBeenCalledTimes(1);
    expect(catalogueRefresh).not.toHaveBeenCalled();

    await advance(10_000);
    expect(client.list).toHaveBeenCalledTimes(2);
    expect(catalogueRefresh).toHaveBeenCalledTimes(1);

    client.list.mockResolvedValue(response("ingested"));
    await advance(10_000);
    expect(client.list).toHaveBeenCalledTimes(3);
    expect(catalogueRefresh).toHaveBeenCalledTimes(2);
    expect(view.result.current.index.hasPending).toBe(false);

    await advance(30_000);
    expect(client.list).toHaveBeenCalledTimes(3);
    expect(setInterval).toHaveBeenCalledTimes(1);
  });
});
