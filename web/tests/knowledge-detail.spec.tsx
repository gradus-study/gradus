// MIT-licensed project file (not derived from DeepTutor sources).
import { readFileSync } from "node:fs";
import { createRef } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/mock-academic-metadata";

import {
  KnowledgeCatalog,
  LibraryPermissions,
} from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeBookDetail } from "@/features/ui-layout/tm/knowledge/KnowledgeBookDetail";
import {
  OcrQueueFile,
  OcrQueueIndex,
} from "@/features/ui-layout/tm/knowledge/ocr-queue-model";
import { initI18n } from "@/i18n/init";
import { decodeReaderBookId, encodeReaderBookId } from "@/lib/reader/book-id";
import { readerPageRoute } from "@/lib/learning-routes";

import {
  rawBook,
  rawCatalog,
  rawLibrary,
  rawQueueFile,
} from "./knowledge-fixtures";

const device = vi.hoisted(() => ({ desktop: true }));
vi.mock("@/hooks/useDevice", () => ({
  useDevice: () => ({
    device: device.desktop ? "desktop" : "mobile",
    isMobile: !device.desktop,
    isTablet: false,
    isDesktop: device.desktop,
    isCompact: !device.desktop,
  }),
}));

initI18n("en");

function ownCatalog() {
  return KnowledgeCatalog.fromResponse(
    rawCatalog({
      items: [
        rawBook({
          book_id: "b1",
          kb_id: "user:kb:mine",
          kb_name: "Mine",
          kb_source: "user",
          document_key: "raw/control.pdf",
          file_name: "control.pdf",
          title: "Automatic Control",
          display_label: "Automatic Control: Principles",
          subtitle: "A first course",
          authors: ["Zhang Ming"],
          authors_et_al: true,
          translators: ["Li Hua"],
          edition: "3rd edition",
          year: 2021,
          publisher: "Science Press",
          isbn: "978-7-03-000000-0",
          discipline: "engineering",
          page_count: 420,
          indexed: false,
          ocr: {
            state: "partial",
            gap_pages: [3, 4],
            error: "parser said no",
            attempts: 3,
          },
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
    { isAdmin: false },
  );
}

describe("KnowledgeBookDetail", () => {
  beforeEach(() => {
    device.desktop = true;
  });

  it("shows title and author, puts the subject in the collapsed block, and never the path, parser error, attempts or task", () => {
    const catalog = ownCatalog();
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    expect(screen.getByRole("heading", { name: "Automatic Control: Principles" })).toBeInTheDocument();
    expect(screen.getByText("Zhang Ming et al.")).toBeInTheDocument();
    const bibliography = screen.getByText("Book information").closest("details");
    expect(bibliography).not.toBeNull();
    const fields = within(bibliography as HTMLElement);
    expect(fields.getByText("Discipline")).toBeInTheDocument();
    expect(fields.getByText("Engineering")).toBeInTheDocument();
    expect(screen.getAllByText("Engineering")).toHaveLength(1);
    expect(screen.getByText("Li Hua")).toBeInTheDocument();
    expect(screen.getByText("Science Press")).toBeInTheDocument();
    expect(screen.getByText("2021")).toBeInTheDocument();
    expect(screen.getByText("978-7-03-000000-0")).toBeInTheDocument();
    expect(screen.getByText("420")).toBeInTheDocument();
    expect(screen.getByText("2 pages not recognised")).toBeInTheDocument();
    expect(
      screen.getByText("Some pages weren't recognised; their text may be missing."),
    ).toBeInTheDocument();
    expect(fields.getByText("Not indexed")).toHaveClass("kn-detail-marker");
    expect(screen.queryByText(/control\.pdf/)).not.toBeInTheDocument();
    expect(screen.queryByText(/parser said no/)).not.toBeInTheDocument();
    expect(screen.queryByText(/attempts?/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/task/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Read" })).not.toBeInTheDocument();
  });

  it("collapses the bibliographic block and hides empty fields", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [
          rawBook({
            book_id: "b-sparse",
            title: "Linear Algebra",
            authors: ["unknown"],
            discipline: "unknown",
            publisher: null,
            year: null,
            isbn: null,
            page_count: null,
            translators: [],
            ocr: { state: "done" },
          }),
        ],
        libraries: [rawLibrary()],
      }),
      { isAdmin: false },
    );
    const { container } = render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    const details = container.querySelector("details");
    expect(details).not.toBeNull();
    expect(details).not.toHaveAttribute("open");
    expect(screen.getByText("Book information")).toBeInTheDocument();
    for (const label of ["Discipline", "Publisher", "Year", "ISBN", "Pages", "Translators"]) {
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    }
    expect(screen.getByText("Knowledge base")).toBeInTheDocument();
    expect(screen.getByText("Textbooks")).toBeInTheDocument();
    expect(screen.queryByText(/unknown/i)).not.toBeInTheDocument();
    expect(screen.queryByText("Recognised")).not.toBeInTheDocument();
    expect(screen.queryByText("—")).not.toBeInTheDocument();
  });

  it("collapses the bibliographic block when another book is selected", async () => {
    const user = userEvent.setup();
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [
          rawBook({ book_id: "book-a", title: "Book A" }),
          rawBook({ book_id: "book-b", title: "Book B" }),
        ],
        libraries: [rawLibrary()],
      }),
      { isAdmin: false },
    );
    const permissions = new LibraryPermissions(catalog.libraries[0], false);
    const detailFor = (bookId: string) => (
      <KnowledgeBookDetail
        book={catalog.items.find((book) => book.bookId === bookId)!}
        library={catalog.libraries[0]}
        permissions={permissions}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />
    );
    const { rerender } = render(detailFor("book-a"));

    const firstDetails = screen
      .getByText("Book information")
      .closest("details") as HTMLDetailsElement;
    await user.click(screen.getByText("Book information"));
    expect(firstDetails.open).toBe(true);

    rerender(detailFor("book-b"));

    expect(screen.getByText("Book B")).toBeInTheDocument();
    const secondDetails = screen
      .getByText("Book information")
      .closest("details") as HTMLDetailsElement;
    expect(secondDetails.open).toBe(false);
    expect(secondDetails).not.toHaveAttribute("open");
  });

  it("shows index markers in the book information block only", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [
          rawBook({ book_id: "b-normal", indexed: true }),
          rawBook({ book_id: "b-unindexed", indexed: false }),
          rawBook({
            book_id: "b-excluded",
            indexed: true,
            ocr: { state: "excluded" },
          }),
          rawBook({
            book_id: "b-both",
            indexed: false,
            ocr: { state: "excluded" },
          }),
        ],
        libraries: [rawLibrary()],
      }),
      { isAdmin: false },
    );
    const permissions = new LibraryPermissions(catalog.libraries[0], false);
    const details = (book: (typeof catalog.items)[number]) => (
      <KnowledgeBookDetail
        book={book}
        library={catalog.libraries[0]}
        permissions={permissions}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />
    );

    const { rerender } = render(details(catalog.items[0]));
    expect(screen.queryByText("Not indexed")).not.toBeInTheDocument();
    expect(screen.queryByText("Excluded from search")).not.toBeInTheDocument();

    rerender(details(catalog.items[1]));
    let bibliography = screen
      .getByText("Book information")
      .closest("details") as HTMLElement;
    expect(within(bibliography).getByText("Not indexed")).toHaveClass(
      "kn-detail-marker",
    );
    expect(
      within(bibliography).queryByText("Excluded from search"),
    ).not.toBeInTheDocument();

    rerender(details(catalog.items[2]));
    bibliography = screen
      .getByText("Book information")
      .closest("details") as HTMLElement;
    expect(
      within(bibliography).getByText("Excluded from search"),
    ).toHaveClass("kn-detail-marker");
    expect(
      within(bibliography).queryByText("Not indexed"),
    ).not.toBeInTheDocument();

    rerender(details(catalog.items[3]));
    bibliography = screen
      .getByText("Book information")
      .closest("details") as HTMLElement;
    expect(within(bibliography).getByText("Not indexed")).toBeInTheDocument();
    expect(
      within(bibliography).getByText("Excluded from search"),
    ).toBeInTheDocument();
  });

  it("names a queued book as recognising in the detail", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [rawBook({ ocr: { state: "queued" } })],
        libraries: [rawLibrary()],
      }),
      { isAdmin: false },
    );
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    expect(screen.getByText("Recognising")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Recognition is still running. Text search may be incomplete until it finishes.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Queued for recognition/)).not.toBeInTheDocument();
  });

  it("keeps Read and the quiet delete control in one row, or the delete control alone", () => {
    const catalog = ownCatalog();
    const href = "/learning/reader/kb1.book.page";
    const { container, rerender } = render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        readerHref={href}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    const row = container.querySelector(".kn-detail-action-row");
    expect(row).not.toBeNull();
    expect(
      within(row as HTMLElement).getByRole("link", { name: "Read" }),
    ).toHaveAttribute("href", href);
    const deleteButton = within(row as HTMLElement).getByRole("button", {
      name: "Delete this book",
    });
    expect(deleteButton).toHaveTextContent("Delete");
    expect(deleteButton).not.toHaveClass("kn-detail-read");

    rerender(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );
    const soloRow = container.querySelector(".kn-detail-action-row");
    expect(soloRow).not.toBeNull();
    expect(
      within(soloRow as HTMLElement).queryByRole("link", { name: "Read" }),
    ).not.toBeInTheDocument();
    expect(
      within(soloRow as HTMLElement).getByRole("button", {
        name: "Delete this book",
      }),
    ).toBeInTheDocument();
  });

  it("confirms in place before deleting and calls the delete handler", async () => {
    const user = userEvent.setup();
    const catalog = ownCatalog();
    const onDeleted = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={onClose}
        onDeleted={onDeleted}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Delete this book" }));
    expect(
      screen.getByText('Delete this book from "Mine"?'),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete" }));
    expect(onDeleted).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("deletes a failed upload through its queue row with the same confirm", async () => {
    const user = userEvent.setup();
    const catalog = ownCatalog();
    const index = OcrQueueIndex.fromEntries(
      OcrQueueFile.list("user:kb:mine", {
        files: [
          rawQueueFile({
            kb_name: "Mine",
            name: "control.pdf",
            state: "failed_or_manual",
          }),
        ],
      }),
    );
    const queueStatus = index.statusFor("user:kb:mine", catalog.items[0]);
    const onDeleted = vi.fn().mockResolvedValue(undefined);
    const onDeleteFailed = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        queue={queueStatus}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={onClose}
        onDeleted={onDeleted}
        onDeleteFailed={onDeleteFailed}
        onReupload={vi.fn()}
      />,
    );

    expect(
      screen.getByRole("button", { name: "Re-upload" }),
    ).toBeInTheDocument();
    const trigger = screen.getByRole("button", {
      name: "Delete this failed upload",
    });
    expect(trigger).toHaveTextContent("Delete");
    await user.click(trigger);

    expect(
      screen.getByText(
        'Delete "Automatic Control: Principles" from the OCR queue?',
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();

    await user.keyboard("{Escape}");
    expect(
      screen.queryByText(
        'Delete "Automatic Control: Principles" from the OCR queue?',
      ),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    ).toHaveFocus();
    expect(onDeleteFailed).not.toHaveBeenCalled();

    await user.click(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    );
    await user.click(screen.getByRole("button", { name: "Delete" }));

    expect(onDeleteFailed).toHaveBeenCalledTimes(1);
    expect(onDeleted).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("restores the action row and focuses Delete after Cancel", async () => {
    const user = userEvent.setup();
    const catalog = ownCatalog();
    const onDeleted = vi.fn();
    const href = "/learning/reader/kb1.book.page";
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        readerHref={href}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={onDeleted}
      />,
    );

    const trigger = screen.getByRole("button", { name: "Delete this book" });
    await user.click(trigger);
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(onDeleted).not.toHaveBeenCalled();
    expect(
      screen.queryByText('Delete this book from "Mine"?'),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Read" })).toHaveAttribute(
      "href",
      href,
    );
    expect(
      screen.getByRole("button", { name: "Delete this book" }),
    ).toHaveFocus();
  });

  it("cancels the confirmation on Escape and focuses Delete", async () => {
    const user = userEvent.setup();
    const catalog = ownCatalog();
    const onClose = vi.fn();
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={onClose}
        onDeleted={vi.fn()}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Delete this book" }));
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await user.keyboard("{Escape}");

    expect(
      screen.queryByText('Delete this book from "Mine"?'),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Delete this book" }),
    ).toHaveFocus();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("hides the delete control for non-admins", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [rawBook()],
        libraries: [rawLibrary()],
      }),
      { isAdmin: false },
    );
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    expect(
      screen.queryByRole("button", { name: "Delete this book" }),
    ).not.toBeInTheDocument();
  });

  it("moves focus into the desktop panel and closes on Escape", async () => {
    const user = userEvent.setup();
    const catalog = ownCatalog();
    const onClose = vi.fn();
    render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], false)}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={onClose}
        onDeleted={vi.fn()}
      />,
    );
    expect(screen.getByRole("complementary")).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("keeps the desktop panel in view and scrolls a tall panel inside itself", () => {
    const css = readFileSync(
      "features/ui-layout/tm/knowledge/knowledge.css",
      "utf8",
    );
    const rule = css.match(/\.kn-detail\s*\{([^}]*)\}/)?.[1] ?? "";

    expect(rule).toMatch(/position:\s*sticky/);
    expect(rule).toMatch(/top:\s*16px/);
    expect(rule).toMatch(/max-height:\s*calc\(100dvh - 84px\)/);
    expect(rule).toMatch(/overflow-y:\s*auto/);
  });

  describe("the read entry", () => {
    function detailFor(
      overrides: Parameters<typeof rawBook>[0],
      readerHref: string | undefined,
    ) {
      const catalog = KnowledgeCatalog.fromResponse(
        rawCatalog({
          items: [rawBook(overrides)],
          libraries: [rawLibrary({ kb_id: "admin:kb:textbooks", name: "Textbooks" })],
        }),
        { isAdmin: false },
      );
      return (
        <KnowledgeBookDetail
          book={catalog.items[0]}
          library={catalog.libraries[0]}
          permissions={new LibraryPermissions(catalog.libraries[0], false)}
          readerHref={readerHref}
          returnFocusRef={createRef<HTMLElement>()}
          onClose={vi.fn()}
          onDeleted={vi.fn()}
        />
      );
    }

    it("links to the full-screen reader with the kb1 id", () => {
      const href = readerPageRoute(
        encodeReaderBookId("Textbooks", "books/control.pdf"),
      );
      render(detailFor({}, href));

      const link = screen.getByRole("link", { name: "Read" });
      expect(link).toHaveClass("kn-detail-read");
      expect(link).toHaveAttribute("href", href);
      expect(href).toContain(
        encodeURIComponent(
          encodeReaderBookId("Textbooks", "books/control.pdf"),
        ),
      );
    });

    it("opens the reader for a book in a Chinese-named library", () => {
      const catalog = KnowledgeCatalog.fromResponse(
        rawCatalog({
          items: [
            rawBook({
              book_id: "b-zh",
              kb_id: "user:kb:我的资料",
              kb_name: "我的资料",
              kb_source: "user",
              document_key: "题库/错题.pdf",
              file_name: "错题.pdf",
              title: "错题精讲",
              page_count: 12,
              ocr: { state: "done" },
              indexed: true,
            }),
          ],
          libraries: [
            rawLibrary({
              kb_id: "user:kb:我的资料",
              name: "我的资料",
              source: "user",
              read_only: false,
              book_count: 1,
            }),
          ],
        }),
        { isAdmin: false },
      );
      const book = catalog.items[0];
      const library = catalog.libraries[0];
      const permissions = new LibraryPermissions(library, false);
      const bookId = permissions.readerBookId(book);
      expect(bookId).toBe(encodeReaderBookId("我的资料", "题库/错题.pdf"));
      expect(decodeReaderBookId(bookId!)).toEqual({
        kbName: "我的资料",
        documentKey: "题库/错题.pdf",
      });
      const href = readerPageRoute(bookId!);
      expect(href).toContain(encodeURIComponent(bookId!));

      render(
        <KnowledgeBookDetail
          book={book}
          library={library}
          permissions={permissions}
          readerHref={href}
          returnFocusRef={createRef<HTMLElement>()}
          onClose={vi.fn()}
          onDeleted={vi.fn()}
        />,
      );
      expect(screen.getByRole("link", { name: "Read" })).toHaveAttribute(
        "href",
        href,
      );
    });

    it("hides the entry when recognition failed", () => {
      render(
        detailFor(
          { ocr: { state: "failed" } },
          "/learning/reader/kb1.book.page",
        ),
      );

      expect(
        screen.queryByRole("link", { name: "Read" }),
      ).not.toBeInTheDocument();
    });

    it("hides the entry when the book is not in the library yet", () => {
      render(
        detailFor(
          { document_key: null },
          "/learning/reader/kb1.book.page",
        ),
      );

      expect(
        screen.queryByRole("link", { name: "Read" }),
      ).not.toBeInTheDocument();
    });

    it("hides the entry when the book has no page at all", () => {
      render(
        detailFor(
          { page_count: 0 },
          "/learning/reader/kb1.book.page",
        ),
      );
      expect(
        screen.queryByRole("link", { name: "Read" }),
      ).not.toBeInTheDocument();
    });

    it("shows the entry for a stock book whose page count was never recorded", () => {
      render(
        detailFor(
          { page_count: null, ocr: { state: "done" } },
          "/learning/reader/kb1.book.page",
        ),
      );
      expect(
        screen.getByRole("link", { name: "Read" }),
      ).toHaveAttribute("href", "/learning/reader/kb1.book.page");
    });
  });
});
