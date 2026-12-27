// MIT-licensed project file (not derived from DeepTutor sources).
/** Book detail presents bibliographic fields and recognition metadata. */

import { createRef } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import {
  KnowledgeCatalog, LibraryPermissions,
} from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeBookDetail } from "@/features/ui-layout/tm/knowledge/KnowledgeBookDetail";
import { rawBook, rawCatalog, rawLibrary } from "./knowledge-fixtures";
import { device, ownCatalog } from "./helpers/knowledge-detail";

vi.mock("@/hooks/useDevice", async () => (await import("./helpers/knowledge-detail")).deviceModule());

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
});
