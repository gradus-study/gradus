// MIT-licensed project file (not derived from DeepTutor sources).
/** Book detail reader entry visibility and destinations. */

import { createRef } from "react";
import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import {
  KnowledgeCatalog, LibraryPermissions,
} from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeBookDetail } from "@/features/ui-layout/tm/knowledge/KnowledgeBookDetail";
import { decodeReaderBookId, encodeReaderBookId } from "@/core/reading/book-id";
import { readerPageRoute } from "@/lib/learning-routes";
import { rawBook, rawCatalog, rawLibrary } from "./knowledge-fixtures";
import { device } from "./helpers/knowledge-detail";


describe("KnowledgeBookDetail", () => {
  beforeEach(() => {
    device.desktop = true;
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
              document_id: "doc-wrong-answers",
              path: "题库/错题.pdf",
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
      expect(bookId).toBe(
        encodeReaderBookId("我的资料", "题库/错题.pdf", "doc-wrong-answers"),
      );
      expect(decodeReaderBookId(bookId!)).toEqual({
        kbName: "我的资料",
        documentKey: "题库/错题.pdf",
        documentId: "doc-wrong-answers",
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
          { path: null },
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
