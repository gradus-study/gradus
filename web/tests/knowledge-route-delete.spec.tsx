// MIT-licensed project file (not derived from DeepTutor sources).
/** Knowledge page deletion confirmation and removal behavior. */
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/mock-academic-metadata";
import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import { TmKnowledgePage } from "@/features/ui-layout/tm/knowledge/TmKnowledgePage";
import { rawCatalog } from "./knowledge-fixtures";
import {
  MINE_KB, TEXTBOOKS_KB, failedMineBook, failedMineQueue, mineLibrary, nav, otherMineBook, queue,
  resetRouteState, scopedCatalog, textbooksBook, textbooksLibrary,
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

  it("deletes a failed upload after confirming and then drops its row", async () => {
    const user = userEvent.setup();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    const failedCatalog = rawCatalog({
      total: 1,
      items: [failedMineBook()],
      libraries: [mineLibrary({ book_count: 1, ocr: { failed: 1 } })],
    });
    const emptyCatalog = rawCatalog({
      total: 0,
      items: [],
      libraries: [mineLibrary({ book_count: 0 })],
    });
    let deleted = false;
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async () =>
      deleted ? emptyCatalog : failedCatalog,
    );
    queue.list.mockResolvedValue(failedMineQueue());
    queue.remove.mockImplementation(async () => {
      deleted = true;
      queue.list.mockResolvedValue({ files: [] });
    });

    render(<TmKnowledgePage />);
    const deleteButton = await screen.findByRole("button", {
      name: "Delete this failed upload",
    });
    expect(screen.getByText("Recognition failed")).toBeInTheDocument();
    expect(
      screen.getByRole("tab", { name: /Mine, 1 book/ }),
    ).toBeInTheDocument();
    const catalogReads = vi.mocked(KnowledgeCatalogClient.list).mock.calls.length;

    await user.click(deleteButton);
    expect(
      screen.getByText('Delete "Mine Handbook" from the OCR queue?'),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete" }));

    await waitFor(() =>
      expect(queue.remove).toHaveBeenCalledWith(
        "user:kb:mine",
        "row-failed",
      ),
    );
    await waitFor(() =>
      expect(screen.queryByText("Recognition failed")).not.toBeInTheDocument(),
    );
    await waitFor(() =>
      expect(
        screen.getByRole("tab", { name: /Mine, 0 books/ }),
      ).toBeInTheDocument(),
    );
    await waitFor(() =>
      expect(
        vi.mocked(KnowledgeCatalogClient.list).mock.calls.length,
      ).toBeGreaterThan(catalogReads),
    );
  });

  it("keeps a deleted failed row gone when the follow-up refresh fails", async () => {
    const user = userEvent.setup();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    const failedCatalog = rawCatalog({
      total: 1,
      items: [failedMineBook()],
      libraries: [mineLibrary({ book_count: 1, ocr: { failed: 1 } })],
    });
    vi.mocked(KnowledgeCatalogClient.list)
      .mockResolvedValueOnce(failedCatalog)
      .mockRejectedValue(new Error("catalog refresh failed"));
    queue.list.mockResolvedValueOnce(failedMineQueue());
    queue.remove.mockImplementation(async () => {
      queue.list.mockRejectedValue(new Error("queue refresh failed"));
    });

    render(<TmKnowledgePage />);
    expect(await screen.findByText("Mine Handbook")).toBeInTheDocument();
    const catalogReads = vi.mocked(KnowledgeCatalogClient.list).mock.calls.length;
    const queueReads = queue.list.mock.calls.length;

    await user.click(
      await screen.findByRole("button", {
        name: "Delete this failed upload",
      }),
    );
    await user.click(screen.getByRole("button", { name: "Delete" }));

    await waitFor(() =>
      expect(queue.remove).toHaveBeenCalledWith("user:kb:mine", "row-failed"),
    );
    await waitFor(() =>
      expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument(),
    );
    expect(screen.queryByText("Delete failed")).not.toBeInTheDocument();
    // Both follow-up reads were attempted, even though each one failed.
    await waitFor(() =>
      expect(queue.list.mock.calls.length).toBeGreaterThan(queueReads),
    );
    await waitFor(() =>
      expect(
        vi.mocked(KnowledgeCatalogClient.list).mock.calls.length,
      ).toBeGreaterThan(catalogReads),
    );
  });

  it("does not clear a tombstone from a search or discipline-filtered snapshot", async () => {
    const user = userEvent.setup();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    const payload = () =>
      rawCatalog({
        items: [
          failedMineBook({ discipline: "math" }),
          otherMineBook({ discipline: "engineering" }),
          textbooksBook({ discipline: "engineering" }),
        ],
        libraries: [
          mineLibrary({ book_count: 2, ocr: { failed: 1 } }),
          textbooksLibrary({ book_count: 1 }),
        ],
        disciplines: [{ value: "engineering", count: 2 }],
      });
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async (query) =>
      scopedCatalog(payload(), query),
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

    // The discipline-filtered snapshot omits the book, but it is narrowed,
    // so it cannot prove the delete landed.
    await user.selectOptions(
      screen.getByLabelText("All disciplines"),
      "engineering",
    );
    await waitFor(() =>
      expect(
        vi.mocked(KnowledgeCatalogClient.list).mock.calls.at(-1)?.[0]
          .discipline,
      ).toBe("engineering"),
    );
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();

    // Back on every discipline the stale catalog still lists it; the
    // tombstone keeps hiding it.
    await user.selectOptions(screen.getByLabelText("All disciplines"), "");
    expect(await screen.findByText("Other Mine Book")).toBeInTheDocument();
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();

    // A search snapshot is narrowed the same way.
    const search = screen.getByRole("searchbox");
    await user.type(search, "Other");
    await waitFor(() =>
      expect(
        vi.mocked(KnowledgeCatalogClient.list).mock.calls.at(-1)?.[0].search,
      ).toBe("Other"),
    );
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();
    await user.clear(search);
    expect(await screen.findByText("Other Mine Book")).toBeInTheDocument();
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();
  });

  it("does not clear a tombstone when another library's snapshot omits the book", async () => {
    const user = userEvent.setup();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async (query) =>
      scopedCatalog(
        rawCatalog({
          items: [failedMineBook(), otherMineBook(), textbooksBook()],
          libraries: [
            mineLibrary({ book_count: 2, ocr: { failed: 1 } }),
            textbooksLibrary({ book_count: 1 }),
          ],
        }),
        query,
      ),
    );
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
    await waitFor(() =>
      expect(KnowledgeCatalogClient.list).toHaveBeenCalledTimes(2),
    );

    // The Textbooks snapshot is scoped to its library, so it cannot prove
    // that the deleted book is gone from Mine.
    nav.search = `kb=${encodeURIComponent(TEXTBOOKS_KB)}`;
    rerender(<TmKnowledgePage />);
    expect(await screen.findByText("Textbooks Manual")).toBeInTheDocument();
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();

    // Back on Mine the catalogue has not caught up and still lists the book;
    // the tombstone must keep hiding it.
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    rerender(<TmKnowledgePage />);
    expect(await screen.findByText("Other Mine Book")).toBeInTheDocument();
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();
  });

  it("clears a tombstone from a complete all-libraries snapshot", async () => {
    const user = userEvent.setup();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    let caughtUp = false;
    const payload = () =>
      rawCatalog({
        items: caughtUp
          ? [otherMineBook(), textbooksBook()]
          : [failedMineBook(), otherMineBook(), textbooksBook()],
        libraries: [
          mineLibrary({ book_count: 2, ocr: { failed: 1 } }),
          textbooksLibrary({ book_count: 1 }),
        ],
      });
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async (query) =>
      scopedCatalog(payload(), query),
    );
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

    // "All libraries" is one complete snapshot, so an omission is proof.
    caughtUp = true;
    nav.search = "";
    rerender(<TmKnowledgePage />);
    expect(await screen.findByText("Other Mine Book")).toBeInTheDocument();
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();

    // A re-upload with the same document key gets the same id and is visible.
    caughtUp = false;
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    rerender(<TmKnowledgePage />);
    expect(await screen.findByText("Mine Handbook")).toBeInTheDocument();
  });

  it("does not clear a tombstone from a truncated page", async () => {
    const user = userEvent.setup();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    const libraries = () => [
      mineLibrary({ book_count: 5, ocr: { failed: 1 } }),
      textbooksLibrary({ book_count: 1 }),
    ];
    const firstPage = () =>
      rawCatalog({
        total: 5,
        offset: 0,
        limit: 2,
        items: [failedMineBook(), otherMineBook()],
        libraries: libraries(),
      });
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async (query) =>
      query.offset === 0
        ? firstPage()
        : rawCatalog({
            total: 5,
            offset: query.offset,
            limit: query.limit,
            items: [],
            libraries: libraries(),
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

    // The page holds two of five books, so the omission is not proof.
    expect(
      await screen.findByRole("button", { name: /Load more/ }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();
  });

  it("clears a confirmed tombstone once its own library stops listing the book", async () => {
    const user = userEvent.setup();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    let caughtUp = false;
    let reuploaded = false;
    vi.mocked(KnowledgeCatalogClient.bookPresence).mockResolvedValue({
      bookId: "mine-book",
      present: false,
    });
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async (query) => {
      if (query.kbId === TEXTBOOKS_KB) {
        return scopedCatalog(
          rawCatalog({
            items: [textbooksBook()],
            libraries: [
              mineLibrary({ book_count: reuploaded ? 2 : 1 }),
              textbooksLibrary({ book_count: 1 }),
            ],
          }),
          query,
        );
      }
      return rawCatalog({
        total: 300,
        offset: query.offset,
        limit: query.limit,
        items: caughtUp
          ? [otherMineBook()]
          : [failedMineBook(), otherMineBook()],
        libraries: [
          mineLibrary({ book_count: reuploaded ? 2 : 1, ocr: { failed: 1 } }),
          textbooksLibrary({ book_count: 1 }),
        ],
      });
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
    await waitFor(() =>
      expect(KnowledgeCatalogClient.bookPresence).toHaveBeenCalledWith(
        MINE_KB,
        "books/mine.pdf",
        expect.anything(),
      ),
    );

    // Another library's snapshot proves nothing about Mine, even after the
    // server confirmed the delete.
    nav.search = `kb=${encodeURIComponent(TEXTBOOKS_KB)}`;
    rerender(<TmKnowledgePage />);
    expect(await screen.findByText("Textbooks Manual")).toBeInTheDocument();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    rerender(<TmKnowledgePage />);
    expect(await screen.findByText("Other Mine Book")).toBeInTheDocument();
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();

    // No snapshot ever held all 300 books. Once Mine's own first page stops
    // listing the book, the confirmed tombstone can go without a complete
    // snapshot.
    caughtUp = true;
    nav.search = `kb=${encodeURIComponent(TEXTBOOKS_KB)}`;
    rerender(<TmKnowledgePage />);
    expect(await screen.findByText("Textbooks Manual")).toBeInTheDocument();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    rerender(<TmKnowledgePage />);
    expect(await screen.findByText("Other Mine Book")).toBeInTheDocument();
    expect(screen.queryByText("Mine Handbook")).not.toBeInTheDocument();

    // A re-upload with the same document key proves the tombstone is gone.
    caughtUp = false;
    reuploaded = true;
    nav.search = `kb=${encodeURIComponent(TEXTBOOKS_KB)}`;
    rerender(<TmKnowledgePage />);
    expect(await screen.findByText("Textbooks Manual")).toBeInTheDocument();
    nav.search = `kb=${encodeURIComponent(MINE_KB)}`;
    rerender(<TmKnowledgePage />);
    expect(await screen.findByText("Mine Handbook")).toBeInTheDocument();
  });
});
