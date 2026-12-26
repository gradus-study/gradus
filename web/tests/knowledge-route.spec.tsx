// MIT-licensed project file (not derived from DeepTutor sources).
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/mock-academic-metadata";

import { invalidateKnowledgeCaches } from "@/features/knowledge/api/client";
import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import type { CatalogBookPresence } from "@/features/ui-layout/tm/knowledge/catalog-api";
import type { CatalogQuery } from "@/features/ui-layout/tm/knowledge/catalog-model";
import { TmKnowledgePage } from "@/features/ui-layout/tm/knowledge/TmKnowledgePage";
import { initI18n } from "@/i18n/init";
import { decodeReaderBookId, encodeReaderBookId } from "@/lib/reader/book-id";
import { knowledgeBookRoute } from "@/lib/resource-routes";

import {
  type RawBookOverrides,
  type RawLibraryOverrides,
  rawBook,
  rawCatalog,
  rawLibrary,
  rawQueueFile,
} from "./knowledge-fixtures";

const nav = vi.hoisted(() => ({
  kbName: null as string | null,
  search: "",
  pathname: "/knowledge-bases",
  replace: vi.fn(),
  push: vi.fn(),
}));
const auth = vi.hoisted(() => ({ isAdmin: false, loading: false }));
const queue = vi.hoisted(() => ({ list: vi.fn(), remove: vi.fn() }));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: nav.replace, push: nav.push }),
  usePathname: () => nav.pathname,
  useSearchParams: () => new URLSearchParams(nav.search),
  useParams: () => (nav.kbName ? { kbName: nav.kbName } : {}),
}));
vi.mock("@/hooks/useAuthStatus", () => ({
  useAuthStatus: () => ({
    enabled: true,
    authenticated: true,
    isAdmin: auth.isAdmin,
    userId: "u1",
    statusAvailable: true,
    loading: auth.loading,
  }),
}));
vi.mock("@/hooks/useDevice", () => ({
  useDevice: () => ({
    device: "desktop",
    isMobile: false,
    isTablet: false,
    isDesktop: true,
    isCompact: false,
  }),
}));
vi.mock("@/features/knowledge/api/ocrQueue", () => ({
  OcrQueueClient: queue,
}));

initI18n("en");

/**
 * The catalogue endpoint scopes both `items` and `total` by the request
 * query. The page's mock has to do the same, or a missing book proves
 * nothing: it may simply belong to another library or fail the search.
 */
function scopedCatalog(
  payload: ReturnType<typeof rawCatalog>,
  query: Pick<
    CatalogQuery,
    "kbId" | "search" | "discipline" | "offset" | "limit"
  >,
) {
  const term = query.search.trim().toLowerCase();
  const items = payload.items.filter((book) => {
    if (query.kbId && book.kb_id !== query.kbId) return false;
    if (query.discipline && book.discipline !== query.discipline) {
      return false;
    }
    if (!term) return true;
    return [
      book.title,
      book.file_name,
      book.authors.join(" "),
      book.isbn ?? "",
    ]
      .join(" ")
      .toLowerCase()
      .includes(term);
  });
  const offset = query.offset ?? 0;
  const limit = query.limit ?? 50;
  return {
    ...payload,
    total: items.length,
    offset,
    limit,
    items: items.slice(offset, offset + limit),
  };
}

const MINE_KB = "user:kb:mine";
const TEXTBOOKS_KB = "admin:kb:textbooks";

function mineLibrary(overrides: RawLibraryOverrides = {}) {
  return rawLibrary({
    kb_id: MINE_KB,
    name: "Mine",
    source: "user",
    read_only: false,
    ...overrides,
  });
}

function textbooksLibrary(overrides: RawLibraryOverrides = {}) {
  return rawLibrary({
    kb_id: TEXTBOOKS_KB,
    name: "Textbooks",
    ...overrides,
  });
}

function failedMineBook(overrides: RawBookOverrides = {}) {
  return rawBook({
    book_id: "mine-book",
    kb_id: MINE_KB,
    kb_name: "Mine",
    kb_source: "user",
    document_key: "books/mine.pdf",
    file_name: "mine.pdf",
    title: "Mine Handbook",
    ocr: { state: "failed" },
    ...overrides,
  });
}

function otherMineBook(overrides: RawBookOverrides = {}) {
  return rawBook({
    book_id: "mine-other",
    kb_id: MINE_KB,
    kb_name: "Mine",
    kb_source: "user",
    document_key: "books/other.pdf",
    file_name: "other.pdf",
    title: "Other Mine Book",
    ...overrides,
  });
}

function textbooksBook(overrides: RawBookOverrides = {}) {
  return rawBook({
    book_id: "textbook-book",
    kb_id: TEXTBOOKS_KB,
    kb_name: "Textbooks",
    document_key: "books/textbook.pdf",
    file_name: "textbook.pdf",
    title: "Textbooks Manual",
    ...overrides,
  });
}

function failedMineQueue() {
  return {
    files: [
      rawQueueFile({
        file_id: "row-failed",
        kb_name: "Mine",
        name: "mine.pdf",
        state: "failed_or_manual",
      }),
    ],
  };
}

const response = rawCatalog({
  total: 1,
  items: [rawBook({ book_id: "b1" })],
  libraries: [
    rawLibrary({ kb_id: "admin:kb:textbooks", name: "Textbooks", book_count: 1 }),
    rawLibrary({
      kb_id: "user:kb:mine",
      name: "Mine",
      source: "user",
      read_only: false,
      book_count: 1,
    }),
  ],
});

describe("the knowledge page route", () => {
  beforeEach(() => {
    nav.kbName = null;
    nav.search = "";
    nav.pathname = "/knowledge-bases";
    nav.replace.mockReset();
    auth.isAdmin = false;
    auth.loading = false;
    queue.list.mockReset();
    queue.list.mockResolvedValue({ files: [] });
    queue.remove.mockReset();
    queue.remove.mockResolvedValue(undefined);
    vi.spyOn(KnowledgeCatalogClient, "list").mockImplementation(async (query) =>
      scopedCatalog(response, query),
    );
    vi.spyOn(KnowledgeCatalogClient, "bookPresence")
      .mockReset()
      .mockResolvedValue(null);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("resolves an old name link to the qualified id with replace", async () => {
    nav.kbName = "Textbooks";
    nav.pathname = "/knowledge-bases/Textbooks";
    render(<TmKnowledgePage />);

    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith(
        "/knowledge-bases?kb=admin%3Akb%3Atextbooks",
        { scroll: false },
      ),
    );
  });

  it("lands on all libraries with one plain line when the old link is gone", async () => {
    nav.kbName = "Missing";
    nav.pathname = "/knowledge-bases/Missing";
    render(<TmKnowledgePage />);

    expect(
      await screen.findByText("This knowledge base could not be found. It may have been deleted, or you may not have access."),
    ).toBeInTheDocument();
    expect(nav.replace).toHaveBeenCalledWith("/knowledge-bases", {
      scroll: false,
    });
  });

  it("sends an admin away from the removed engine section", async () => {
    auth.isAdmin = true;
    nav.search = "section=engines";
    render(<TmKnowledgePage />);

    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith("/settings", { scroll: false }),
    );
  });

  it("offers upload on all when a writable library exists, and not on a read-only one", async () => {
    nav.search = "";
    const { rerender } = render(<TmKnowledgePage />);
    expect(
      await screen.findByRole("button", { name: "Upload" }),
    ).toBeInTheDocument();

    nav.search = "kb=admin%3Akb%3Atextbooks";
    nav.pathname = "/knowledge-bases";
    rerender(<TmKnowledgePage />);
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Upload" }),
      ).not.toBeInTheDocument(),
    );
  });

  it("offers upload in a writable library", async () => {
    vi.mocked(KnowledgeCatalogClient.list).mockImplementation(async (query) =>
      scopedCatalog(
        rawCatalog({
          total: 2,
          items: [rawBook(), otherMineBook()],
          libraries: [
            textbooksLibrary({ book_count: 1 }),
            mineLibrary({ book_count: 1 }),
          ],
        }),
        query,
      ),
    );
    nav.search = "kb=user%3Akb%3Amine";
    render(<TmKnowledgePage />);
    expect(
      await screen.findByRole("button", { name: "Upload" }),
    ).toBeInTheDocument();
  });

  it("reads the OCR queue only for the library on screen", async () => {
    const { rerender } = render(<TmKnowledgePage />);
    await screen.findByRole("tab", { name: /Textbooks/ });
    expect(queue.list).not.toHaveBeenCalled();

    nav.search = "kb=user%3Akb%3Amine";
    rerender(<TmKnowledgePage />);
    await waitFor(() =>
      expect(queue.list).toHaveBeenCalledWith("user:kb:mine"),
    );
    expect(queue.list).toHaveBeenCalledTimes(1);
  });

  it("does not read the queue of a library that is not on screen", async () => {
    nav.search = "kb=user%3Akb%3Amine";
    queue.list.mockImplementation((kbRef: string) =>
      Promise.resolve({
        files:
          kbRef === "user:kb:mine"
            ? [
                rawQueueFile({
                  kb_name: "Mine",
                  name: "mine.pdf",
                  state: "failed_or_manual",
                }),
              ]
            : [],
      }),
    );
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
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
          rawLibrary({
            kb_id: "admin:kb:batch",
            name: "Batch",
            book_count: 1,
          }),
        ],
      }),
    );
    render(<TmKnowledgePage />);

    expect(
      await screen.findByRole("button", { name: "Re-upload" }),
    ).toBeInTheDocument();
    expect(queue.list).toHaveBeenCalledWith("user:kb:mine");
    expect(queue.list).not.toHaveBeenCalledWith("admin:kb:batch");
  });

  it("reads one OCR queue per library the page has shown", async () => {
    const queueLibrary = (kbId: string, name: string) =>
      rawLibrary({
        kb_id: kbId,
        name,
        book_count: 1,
      });
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      rawCatalog({
        total: 3,
        items: [
          rawBook({ book_id: "b-one", kb_id: "admin:kb:one", kb_name: "One" }),
          rawBook({ book_id: "b-two", kb_id: "admin:kb:two", kb_name: "Two" }),
          rawBook({
            book_id: "b-three",
            kb_id: "admin:kb:three",
            kb_name: "Three",
          }),
        ],
        libraries: [
          queueLibrary("admin:kb:one", "One"),
          queueLibrary("admin:kb:two", "Two"),
          queueLibrary("admin:kb:three", "Three"),
        ],
      }),
    );
    nav.search = "kb=admin%3Akb%3Aone";
    const { rerender } = render(<TmKnowledgePage />);

    await waitFor(() => expect(queue.list).toHaveBeenCalledTimes(1));
    expect(queue.list).toHaveBeenCalledWith("admin:kb:one");

    nav.search = "kb=admin%3Akb%3Atwo";
    rerender(<TmKnowledgePage />);

    await waitFor(() => expect(queue.list).toHaveBeenCalledTimes(2));
    expect(queue.list).toHaveBeenLastCalledWith("admin:kb:two");
    expect(queue.list).not.toHaveBeenCalledWith("admin:kb:three");
  });

  it("keeps the opened library's pending row when the page shows all libraries", async () => {
    nav.search = "kb=user%3Akb%3Amine";
    queue.list.mockResolvedValue({
      files: [
        rawQueueFile({
          kb_name: "Mine",
          name: "fresh.pdf",
          state: "queued",
        }),
      ],
    });
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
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
      }),
    );
    const { rerender } = render(<TmKnowledgePage />);

    expect(await screen.findByText("fresh.pdf")).toBeInTheDocument();

    nav.search = "";
    rerender(<TmKnowledgePage />);

    expect(await screen.findByText("fresh.pdf")).toBeInTheDocument();
  });

  it("keeps a deep-linked book's library queue when the page shows all libraries", async () => {
    const user = userEvent.setup();
    nav.search = "book=books%2Fcontrol.pdf";
    queue.list.mockResolvedValue({
      files: [
        rawQueueFile({
          kb_name: "Textbooks",
          name: "fresh.pdf",
          state: "queued",
        }),
      ],
    });
    render(<TmKnowledgePage />);

    expect(await screen.findByText("fresh.pdf")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: /All libraries/ }));

    expect(screen.getByText("fresh.pdf")).toBeInTheDocument();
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

  it("reads the uploaded library's queue without opening its tab", async () => {
    const user = userEvent.setup();
    nav.search = "";
    invalidateKnowledgeCaches();
    queue.list.mockImplementation((kbRef: string) =>
      Promise.resolve({
        files:
          kbRef === "user:kb:notes"
            ? [
                rawQueueFile({
                  kb_name: "Notes",
                  name: "fresh.pdf",
                  state: "queued",
                }),
              ]
            : [],
      }),
    );
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      rawCatalog({
        total: 2,
        items: [
          rawBook({
            book_id: "b-mine",
            kb_id: "user:kb:mine",
            kb_name: "Mine",
            kb_source: "user",
            file_name: "mine.pdf",
            document_key: "raw/mine.pdf",
            title: "My Book",
          }),
          rawBook({
            book_id: "b-notes",
            kb_id: "user:kb:notes",
            kb_name: "Notes",
            kb_source: "user",
            file_name: "control.pdf",
            document_key: "raw/control.pdf",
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
          rawLibrary({
            kb_id: "user:kb:notes",
            name: "Notes",
            source: "user",
            read_only: false,
            book_count: 1,
          }),
        ],
      }),
    );
    vi.stubGlobal(
      "fetch",
      vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url =
          typeof input === "string"
            ? input
            : input instanceof URL
              ? input.toString()
              : input.url;
        const body = url.includes("supported-file-types")
          ? {
              extensions: [".pdf"],
              accept: ".pdf",
              max_file_size_bytes: 10 * 1024 * 1024,
              allow_any_extension: false,
            }
          : {};
        return Promise.resolve(
          new Response(JSON.stringify(body), { status: 200 }),
        );
      }),
    );
    const { container } = render(<TmKnowledgePage />);

    await screen.findByRole("tab", { name: /Notes/ });
    expect(queue.list).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Upload" }));
    const dialog = await screen.findByRole("dialog");
    await user.selectOptions(
      within(dialog).getByLabelText("Upload to"),
      "user:kb:notes",
    );
    fireEvent.change(
      container.querySelector('input[type="file"]') as HTMLInputElement,
      {
        target: {
          files: [
            new File(["synthetic"], "fresh.pdf", {
              type: "application/pdf",
            }),
          ],
        },
      },
    );
    const submit = within(dialog).getByRole("button", { name: "Upload" });
    await waitFor(() => expect(submit).toBeEnabled());
    await user.click(submit);

    await waitFor(() =>
      expect(queue.list).toHaveBeenCalledWith("user:kb:notes"),
    );
    expect(queue.list.mock.calls).toEqual([["user:kb:notes"]]);
    expect(await screen.findByText("fresh.pdf")).toBeInTheDocument();
  });

  it("does not show a duplicate note in the detail view", async () => {
    const user = userEvent.setup();
    nav.search = "kb=admin%3Akb%3Atextbooks";
    queue.list.mockResolvedValue({
      files: [
        rawQueueFile({ state: "ingested", duplicate_of: "control.pdf" }),
      ],
    });
    render(<TmKnowledgePage />);

    await user.click(
      await screen.findByRole("button", { name: /Automatic Control/ }),
    );

    const panel = await screen.findByRole("complementary");
    expect(
      within(panel).queryByText("Duplicate of an existing file"),
    ).not.toBeInTheDocument();
  });

  it("keeps the list column in place while the detail column swaps", async () => {
    const user = userEvent.setup();
    const { container } = render(<TmKnowledgePage />);
    const row = await screen.findByRole("button", {
      name: /Automatic Control/,
    });
    const page = container.querySelector(".kn-page") as HTMLElement;
    const layout = container.querySelector(".kn-layout") as HTMLElement;
    const main = container.querySelector(".kn-main") as HTMLElement;
    const classes = () => [page.className, layout.className, main.className];
    const before = classes();

    // No book open: the right column holds one quiet line, not a card.
    expect(
      screen.getByText("Select a book to see details"),
    ).toBeInTheDocument();
    expect(screen.queryByRole("complementary")).toBeNull();

    await user.click(row);
    const panel = await screen.findByRole("complementary");
    expect(screen.queryByText("Select a book to see details")).toBeNull();
    // The same nodes keep the same classes, so nothing on the left resizes.
    expect(container.querySelector(".kn-main")).toBe(main);
    expect(classes()).toEqual(before);
    expect(panel.parentElement).toBe(layout);

    await user.click(within(panel).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("complementary")).toBeNull());
    // Closing returns to the placeholder, not to a one-column page.
    expect(
      screen.getByText("Select a book to see details"),
    ).toBeInTheDocument();
    expect(classes()).toEqual(before);
  });

  it("ends the tab row with the library's options, not a reserved gap", async () => {
    nav.search = "kb=user%3Akb%3Amine";
    const { container } = render(<TmKnowledgePage />);
    const options = await screen.findByRole("button", {
      name: "Actions for Mine",
    });
    const row = container.querySelector(".kn-tabs-row") as HTMLElement;
    // The menu is the row's last item, after the tabs, inside the same row
    // as them; the search row below is a separate sibling.
    expect(row.lastElementChild?.contains(options)).toBe(true);
    expect(row.querySelector('[role="tablist"]')).not.toBeNull();
    expect(row.nextElementSibling?.contains(screen.getByRole("searchbox")))
      .toBe(true);
  });

  it("shows no placeholder when there is no book to select", async () => {
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      rawCatalog({ total: 0, items: [], libraries: response.libraries }),
    );
    render(<TmKnowledgePage />);
    await screen.findAllByRole("tab");
    await waitFor(() =>
      expect(screen.queryByText("Loading…")).not.toBeInTheDocument(),
    );
    expect(screen.queryByText("Select a book to see details")).toBeNull();
  });

  it("preselects the failed row's library in the upload dialog", async () => {
    const user = userEvent.setup();
    // Only the library on screen has its queue read on mount, so the failed
    // row is the Notes tab's.
    nav.search = "kb=user%3Akb%3Anotes";
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({}), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    queue.list.mockImplementation((kbRef: string) =>
      Promise.resolve({
        files:
          kbRef === "user:kb:notes"
            ? [
                rawQueueFile({
                  kb_name: "Notes",
                  name: "control.pdf",
                  state: "failed_or_manual",
                }),
              ]
            : [],
      }),
    );
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      rawCatalog({
        total: 2,
        items: [
          rawBook({
            book_id: "b-mine",
            kb_id: "user:kb:mine",
            kb_name: "Mine",
            kb_source: "user",
            file_name: "mine.pdf",
            document_key: "raw/mine.pdf",
            title: "My Book",
          }),
          rawBook({
            book_id: "b-notes",
            kb_id: "user:kb:notes",
            kb_name: "Notes",
            kb_source: "user",
            file_name: "control.pdf",
            document_key: "raw/control.pdf",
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
          rawLibrary({
            kb_id: "user:kb:notes",
            name: "Notes",
            source: "user",
            read_only: false,
            book_count: 1,
          }),
        ],
      }),
    );
    render(<TmKnowledgePage />);

    await user.click(await screen.findByRole("button", { name: "Re-upload" }));

    expect(await screen.findByLabelText("Upload to")).toHaveValue(
      "user:kb:notes",
    );
  });

  it("prefills My materials when a student has no library of their own yet", async () => {
    const user = userEvent.setup();
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      rawCatalog({
        total: 1,
        items: [rawBook()],
        libraries: [
          rawLibrary({
            kb_id: "admin:kb:textbooks",
            name: "Textbooks",
            book_count: 1,
          }),
        ],
      }),
    );
    render(<TmKnowledgePage />);

    await user.click(
      await screen.findByRole("button", { name: "New knowledge base" }),
    );
    expect(screen.getByLabelText("Name")).toHaveValue("My materials");
  });

  it("opens the book named by ?book= and shows its details", async () => {
    nav.search = "kb=admin%3Akb%3Atextbooks&book=books%2Fcontrol.pdf";
    render(<TmKnowledgePage />);

    expect(
      await screen.findByRole("heading", { name: "Automatic Control" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Read" })).toBeInTheDocument();
  });

  it("resolves a library name in ?kb= and keeps the opened book", async () => {
    nav.search = "kb=Textbooks&book=books%2Fcontrol.pdf";
    render(<TmKnowledgePage />);

    await waitFor(() =>
      expect(nav.replace).toHaveBeenCalledWith(
        "/knowledge-bases?kb=admin%3Akb%3Atextbooks&book=books%2Fcontrol.pdf",
        { scroll: false },
      ),
    );
  });

  it("writes the opened book's document key into the address bar", async () => {
    const user = userEvent.setup();
    render(<TmKnowledgePage />);

    await user.click(
      await screen.findByRole("button", { name: /Automatic Control/ }),
    );
    expect(nav.replace).toHaveBeenCalledWith(
      "/knowledge-bases?book=books%2Fcontrol.pdf",
      { scroll: false },
    );
  });

  it("keeps three purely non-Latin libraries distinct, and routes each tab to its own id", async () => {
    const ids = [
      "user:kb:我的资料",
      "user:kb:课堂笔记",
      "user:kb:错题本",
    ];
    const names = ["我的资料", "课堂笔记", "错题本"];
    vi.mocked(KnowledgeCatalogClient.list).mockResolvedValue(
      rawCatalog({
        total: 0,
        libraries: ids.map((kb_id, index) =>
          rawLibrary({
            kb_id,
            name: names[index],
            source: "user",
            read_only: false,
          }),
        ),
      }),
    );
    const messages: string[] = [];
    vi.spyOn(console, "error").mockImplementation((...args) => {
      messages.push(args.map(String).join(" "));
    });
    vi.spyOn(console, "warn").mockImplementation((...args) => {
      messages.push(args.map(String).join(" "));
    });

    render(<TmKnowledgePage />);

    const tabs = await screen.findAllByRole("tab");
    expect(tabs).toHaveLength(4);
    const domIds = tabs.map((tab) => tab.id);
    expect(new Set(domIds).size).toBe(domIds.length);
    expect(domIds.some((id) => id.endsWith("user-kb-"))).toBe(false);
    for (const id of ids) {
      expect(domIds.some((domId) => domId.includes(encodeURIComponent(id)))).toBe(
        true,
      );
    }
    const controls = tabs.map((tab) => tab.getAttribute("aria-controls"));
    expect(controls.every(Boolean)).toBe(true);
    expect(new Set(controls).size).toBe(controls.length);

    for (const [index, name] of names.entries()) {
      nav.replace.mockClear();
      await userEvent.click(screen.getByRole("tab", { name: new RegExp(name) }));
      await waitFor(() =>
        expect(nav.replace).toHaveBeenCalledWith(
          `/knowledge-bases?kb=${encodeURIComponent(ids[index])}`,
          { scroll: false },
        ),
      );
    }
    expect(messages).toEqual([]);
  });
});

describe("the catalogue link a reader builds", () => {
  it("carries the name and document key the reader book id already holds", () => {
    const bookId = encodeReaderBookId("Textbooks", "books/control.pdf");
    const ref = decodeReaderBookId(bookId);
    expect(ref).not.toBeNull();

    expect(knowledgeBookRoute(ref?.kbName, ref?.documentKey)).toBe(
      "/knowledge-bases?kb=Textbooks&book=books%2Fcontrol.pdf",
    );
  });
});
