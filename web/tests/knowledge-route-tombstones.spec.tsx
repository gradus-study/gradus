// MIT-licensed project file (not derived from DeepTutor sources).
/** Knowledge page keeps deleted books hidden until catalogue presence is confirmed. */
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/mock-academic-metadata";
import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import type { CatalogBookPresence } from "@/features/ui-layout/tm/knowledge/catalog-api";
import { TmKnowledgePage } from "@/features/ui-layout/tm/knowledge/TmKnowledgePage";
import { rawBook, rawCatalog, rawLibrary, rawQueueFile } from "./knowledge-fixtures";
import {
  MINE_KB, TEXTBOOKS_KB, failedMineBook, failedMineQueue, mineLibrary, nav, otherMineBook, queue,
  resetRouteState, scopedCatalog, textbooksLibrary,
} from "./helpers/knowledge-route";

vi.mock("next/navigation", async () => (await import("./helpers/knowledge-route")).navigationModule());
vi.mock("@/hooks/useAuthStatus", async () => (await import("./helpers/knowledge-route")).authModule());
vi.mock("@/hooks/useDevice", async () => (await import("./helpers/knowledge-route")).deviceModule());
vi.mock("@/features/knowledge/api/ocrQueue", async () => (await import("./helpers/knowledge-route")).queueModule());

describe("the knowledge page route", () => {
  beforeEach(() => resetRouteState());

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("keeps a confirmed tombstone when a merged page still lists the book", async () => {
    const user = userEvent.setup();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    let answerPresence: (value: CatalogBookPresence | null) => void = () => {};
    vi.mocked(KnowledgeCatalogClient.bookPresence).mockReturnValue(
      new Promise((resolve) => {
        answerPresence = resolve;
      }),
    );
    const thirdMineBook = rawBook({
      book_id: "mine-third",
      kb_id: MINE_KB,
      kb_name: "Mine",
      kb_source: "user",
      document_key: "books/third.pdf",
      file_name: "third.pdf",
      title: "Third Mine Book",
    });
    const items = [failedMineBook(), otherMineBook(), thirdMineBook];
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async (query) =>
      rawCatalog({
        total: 3,
        offset: query.offset,
        limit: query.limit,
        items: items.slice(query.offset, query.offset + query.limit),
        libraries: [
          mineLibrary({ book_count: 3, ocr: { failed: 1 } }),
          textbooksLibrary({ book_count: 0 }),
        ],
      }),
    );
    queue.list.mockResolvedValue(failedMineQueue());

    render(<TmKnowledgePage />);
    expect(await screen.findByText("Mine Handbook")).toBeInTheDocument();

    await user.click(
      await screen.findByRole("button", {
        name: "Delete this failed upload",
      }),
    );
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument(),
    );
    await waitFor(() =>
      expect(KnowledgeCatalogClient.bookPresence).toHaveBeenCalledWith(
        MINE_KB,
        "books/mine.pdf",
        expect.anything(),
      ),
    );
    await act(async () => {
      answerPresence({ bookId: "mine-book", present: false });
    });
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();

    // The next page merges into the list while the stale first page still
    // holds the deleted row. That merged snapshot is not proof of absence;
    // clearing the confirmed tombstone here would revive the row.
    await user.click(
      await screen.findByRole("button", { name: /Load more/ }),
    );
    expect(await screen.findByText("Third Mine Book")).toBeInTheDocument();
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();
  });

  it("does not ask presence for a queue-only tombstone without a document key", async () => {
    const user = userEvent.setup();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    const digest = "b".repeat(64);
    const uploadOnly = rawBook({
      book_id: "mine-upload-only",
      kb_id: MINE_KB,
      kb_name: "Mine",
      kb_source: "user",
      document_key: null,
      file_name: "queued.pdf",
      title: "Queue Only Book",
      sha256: digest,
      ocr: { state: "failed" },
    });
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async (query) =>
      scopedCatalog(
        rawCatalog({
          items: [uploadOnly],
          libraries: [
            mineLibrary({ book_count: 1, ocr: { failed: 1 } }),
            textbooksLibrary({ book_count: 0 }),
          ],
        }),
        query,
      ),
    );
    queue.list.mockResolvedValue({
      files: [
        rawQueueFile({
          file_id: "row-only",
          kb_name: "Mine",
          name: "queued.pdf",
          sha256: digest,
          state: "failed_or_manual",
        }),
      ],
    });

    const { rerender } = render(<TmKnowledgePage />);
    expect(await screen.findByText("Queue Only Book")).toBeInTheDocument();

    await user.click(
      await screen.findByRole("button", {
        name: "Delete this failed upload",
      }),
    );
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(screen.queryByText("Queue Only Book")).not.toBeInTheDocument(),
    );
    await waitFor(() =>
      expect(queue.remove).toHaveBeenCalledWith(MINE_KB, "row-only"),
    );

    // There is no document key to ask the presence endpoint about; the
    // tombstone still hides a stale snapshot of its own library.
    nav.search = `kb=${encodeURIComponent(TEXTBOOKS_KB)}`;
    rerender(<TmKnowledgePage />);
    await waitFor(() =>
      expect(KnowledgeCatalogClient.list).toHaveBeenCalledTimes(3),
    );
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    rerender(<TmKnowledgePage />);
    await waitFor(() =>
      expect(KnowledgeCatalogClient.list).toHaveBeenCalledTimes(4),
    );
    expect(screen.queryByText("Queue Only Book")).not.toBeInTheDocument();
    expect(KnowledgeCatalogClient.bookPresence).not.toHaveBeenCalled();
  });

  it("clears a tombstone as soon as the server says the book is present", async () => {
    const user = userEvent.setup();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    let answerPresence: (value: CatalogBookPresence | null) => void = () => {};
    vi.mocked(KnowledgeCatalogClient.bookPresence).mockReturnValue(
      new Promise((resolve) => {
        answerPresence = resolve;
      }),
    );
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async (query) =>
      scopedCatalog(
        rawCatalog({
          items: [failedMineBook(), otherMineBook()],
          libraries: [
            mineLibrary({ book_count: 2, ocr: { failed: 1 } }),
            textbooksLibrary({ book_count: 0 }),
          ],
        }),
        query,
      ),
    );
    queue.list.mockResolvedValue(failedMineQueue());

    render(<TmKnowledgePage />);
    expect(await screen.findByText("Mine Handbook")).toBeInTheDocument();

    await user.click(
      await screen.findByRole("button", {
        name: "Delete this failed upload",
      }),
    );
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument(),
    );

    // The stale snapshot still lists the book, so only the present answer can
    // bring its row back.
    await waitFor(() =>
      expect(KnowledgeCatalogClient.bookPresence).toHaveBeenCalledWith(
        MINE_KB,
        "books/mine.pdf",
        expect.anything(),
      ),
    );
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();
    await act(async () => {
      answerPresence({ bookId: "mine-book", present: true });
    });
    expect(await screen.findByText("Mine Handbook")).toBeInTheDocument();
  });

  it("backs off and stops retrying a failed presence lookup", async () => {
    vi.useFakeTimers();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    vi.mocked(KnowledgeCatalogClient.bookPresence).mockResolvedValue(null);
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async (query) =>
      scopedCatalog(
        rawCatalog({
          items: [failedMineBook(), otherMineBook()],
          libraries: [
            mineLibrary({ book_count: 2, ocr: { failed: 1 } }),
            textbooksLibrary({ book_count: 0 }),
          ],
        }),
        query,
      ),
    );
    queue.list.mockResolvedValue(failedMineQueue());

    const { rerender } = render(<TmKnowledgePage />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(screen.getByText("Mine Handbook")).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(KnowledgeCatalogClient.bookPresence).toHaveBeenCalledTimes(1);

    // A catalogue change while the retry is backing off must not resend it.
    nav.search = `kb=${encodeURIComponent(TEXTBOOKS_KB)}`;
    rerender(<TmKnowledgePage />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    rerender(<TmKnowledgePage />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(KnowledgeCatalogClient.bookPresence).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(999);
    });
    expect(KnowledgeCatalogClient.bookPresence).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(KnowledgeCatalogClient.bookPresence).toHaveBeenCalledTimes(2);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_999);
    });
    expect(KnowledgeCatalogClient.bookPresence).toHaveBeenCalledTimes(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(KnowledgeCatalogClient.bookPresence).toHaveBeenCalledTimes(3);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(KnowledgeCatalogClient.bookPresence).toHaveBeenCalledTimes(3);
  });

  it("keeps a deleted failed row hidden by id through a fresh snapshot and forgets it once gone", async () => {
    const user = userEvent.setup();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    const libraries = () => [
      mineLibrary({ book_count: 1, ocr: { failed: 1 } }),
      textbooksLibrary({ book_count: 0 }),
    ];
    const withBook = () =>
      rawCatalog({
        total: 1,
        items: [failedMineBook()],
        libraries: libraries(),
      });
    const withoutBook = () =>
      rawCatalog({ total: 0, items: [], libraries: libraries() });

    let reads = 0;
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async (query) => {
      reads += 1;
      // The delete's follow-up refresh fails; the next successful snapshot
      // still lists the book (the catalogue has not caught up yet).
      if (reads === 2) throw new Error("catalog refresh failed");
      // The fourth snapshot is the one where the book is really gone.
      return scopedCatalog(reads === 4 ? withoutBook() : withBook(), query);
    });
    queue.list.mockResolvedValue(failedMineQueue());

    const { rerender } = render(<TmKnowledgePage />);
    expect(await screen.findByText("Mine Handbook")).toBeInTheDocument();

    await user.click(
      await screen.findByRole("button", {
        name: "Delete this failed upload",
      }),
    );
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument(),
    );

    // A later snapshot still lists the book. It is a new object for the same
    // id, so the tombstone must match the id, not the object.
    nav.search = `kb=${encodeURIComponent(TEXTBOOKS_KB)}`;
    rerender(<TmKnowledgePage />);
    await waitFor(() =>
      expect(KnowledgeCatalogClient.list).toHaveBeenCalledTimes(3),
    );
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();

    // The next snapshot no longer lists it: the tombstone can be pruned.
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    rerender(<TmKnowledgePage />);
    await waitFor(() =>
      expect(KnowledgeCatalogClient.list).toHaveBeenCalledTimes(4),
    );

    // A later snapshot lists the book again (a re-upload): the pruned
    // tombstone must not keep it hidden.
    nav.search = `kb=${encodeURIComponent(TEXTBOOKS_KB)}`;
    rerender(<TmKnowledgePage />);
    await waitFor(() =>
      expect(KnowledgeCatalogClient.list).toHaveBeenCalledTimes(5),
    );
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    rerender(<TmKnowledgePage />);
    expect(await screen.findByText("Mine Handbook")).toBeInTheDocument();
  });

  it("keeps polling while the catalogue still calls an ingested book failed", async () => {
    vi.useFakeTimers();
    nav.search = "kb=user%3Akb%3Amine";
    const catalogueWith = (state: "failed" | "done") =>
      rawCatalog({
        total: 1,
        items: [
          rawBook({
            book_id: "b-mine",
            kb_id: "user:kb:mine",
            kb_name: "Mine",
            kb_source: "user",
            file_name: "mine.pdf",
            document_key: "raw/mine.pdf",
            title: "My Book",
            ocr: { state },
          }),
        ],
        libraries: [
          rawLibrary({
            kb_id: "user:kb:mine",
            name: "Mine",
            source: "user",
            read_only: false,
            book_count: 1,
          }),
        ],
      });
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      catalogueWith("failed"),
    );
    queue.list.mockResolvedValue({
      files: [
        rawQueueFile({
          kb_name: "Mine",
          name: "mine.pdf",
          state: "ingested",
        }),
      ],
    });

    render(<TmKnowledgePage />);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    // The queue's ingested row settles the stale catalogue failure on screen.
    expect(screen.queryByText("Recognition failed")).not.toBeInTheDocument();

    const before = vi.mocked(KnowledgeCatalogClient.list).mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(
      vi.mocked(KnowledgeCatalogClient.list).mock.calls.length,
    ).toBeGreaterThan(before);

    // Once the catalogue agrees, neither the queue nor the catalogue is
    // pending, and the timer stops.
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      catalogueWith("done"),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    const settled = vi.mocked(KnowledgeCatalogClient.list).mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(vi.mocked(KnowledgeCatalogClient.list).mock.calls.length).toBe(
      settled,
    );
  });
});
