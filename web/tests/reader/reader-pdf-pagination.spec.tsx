// MIT-licensed project file (not derived from DeepTutor sources).
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { describe, expect, vi } from "vitest";
import { type CatalogBookRecord } from "@/lib/reader";
import { readerTest } from "../helpers/reader";
import {
  CATALOG,
  PDF_RECORD,
  createPdfReaderHelpers,
  setupPdfHooks,
} from "../helpers/reader-pdf";
import { getPdfMock } from "../helpers/reader-pdf-mock";

const pdf = getPdfMock();

vi.mock("@/page-view/pdf-file", async () => {
  const { openPdfFileMock } = await import("../helpers/reader-pdf-mock");
  return openPdfFileMock();
});

vi.mock("@/page-view/pdfjs", async () => {
  const { pdfjsMock } = await import("../helpers/reader-pdf-mock");
  return pdfjsMock();
});

const {
  pageInput,
  pdfPage,
  readerElement,
  renderReader,
  sourceFor,
  stubPdfGeometry,
  titledSource,
  waitForSwap,
} = createPdfReaderHelpers(pdf);

setupPdfHooks(pdf);

describe("reader original view for PDF books", () => {
  readerTest(
    "keeps following the PDF after a jump to the page already showing",
    async () => {
      const { container } = renderReader();
      await screen.findByAltText("Page 1 of 20");
      await waitForSwap(container);
      await waitFor(() => expect(pdf.rendered).toContain(1));
      const geometry = stubPdfGeometry(container);

      // A contents click or typed page for the page already on screen lands
      // without changing the visible page. That used to strand the pending jump
      // forever, so every later scroll was ignored.
      const input = pageInput();
      fireEvent.change(input, { target: { value: "1" } });
      fireEvent.keyDown(input, { key: "Enter" });
      await act(async () => {
        await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
      });

      await geometry.scrollTo(3);
      await waitFor(() => expect(pageInput().value).toBe("3"));
    },
  );

  readerTest(
    "uses PDF.js's page count when the catalogue omits page_count",
    async () => {
      const record: CatalogBookRecord = { ...PDF_RECORD, pageCount: null };
      const catalog = { ...CATALOG, page_count: null, sections: [] };
      const { container } = renderReader({
        source: sourceFor(record, catalog),
        layout: "paged",
      });

      await waitForSwap(container);
      await waitFor(() =>
        expect(
          container.querySelector("[data-reader-page-total]"),
        ).toHaveTextContent("/ 20"),
      );
      // The PDF renders past the catalogue's one-page list, and the reader can
      // navigate to that last page instead of stopping at page one.
      expect(pdfPage(container, 20)).toBeInTheDocument();
    },
  );

  readerTest(
    "clamps a jump past the PDF's real last page and keeps following it",
    async () => {
      pdf.numPages = 10;
      const { container } = renderReader({
        source: sourceFor(
          { ...PDF_RECORD, pageCount: 20 },
          { ...CATALOG, page_count: 20, sections: [] },
        ),
        initialPageId: "20",
        citedPageId: "20",
        layout: "paged",
      });

      // The catalogue promises 20 pages, so the image phase opens at 20.
      await screen.findByAltText("Page 20 of 20");
      await waitForSwap(container);
      await waitFor(() => expect(pdf.rendered).toContain(10));
      // The PDF's own count wins: the jump landed on its last page, and the
      // position model followed instead of sticking at the missing page 20.
      expect(pageInput().value).toBe("10");
      // The page list shrinks too: the header cannot keep promising pages the
      // document does not have, and the pager stops at the real last page.
      expect(
        container.querySelector("[data-reader-page-total]"),
      ).toHaveTextContent("/ 10");
      expect(screen.getByRole("button", { name: "Next page" })).toHaveAttribute(
        "aria-disabled",
        "true",
      );
      fireEvent.click(screen.getByRole("button", { name: "Next page" }));
      expect(pageInput().value).toBe("10");
      // A typed page past the end clamps to the last real page, not to nothing.
      const input = pageInput();
      fireEvent.change(input, { target: { value: "20" } });
      fireEvent.keyDown(input, { key: "Enter" });
      expect(pageInput().value).toBe("10");
    },
  );

  readerTest(
    "trims a deep link that inflated the page list past the PDF",
    async () => {
      pdf.numPages = 10;
      const documentGate = pdf.gate();
      pdf.documentGate = documentGate;
      const record: CatalogBookRecord = { ...PDF_RECORD, pageCount: null };
      const catalog = { ...CATALOG, page_count: null, sections: [] };
      const { container } = renderReader({
        source: sourceFor(record, catalog),
        initialPageId: "100",
        citedPageId: "100",
        layout: "paged",
      });

      // The citation extends the list to its page while the PDF is still on the
      // wire; that is the only page list the reader has at that point.
      expect(await screen.findByAltText("Page 100 of 100")).toBeInTheDocument();
      expect(pageInput().value).toBe("100");

      documentGate.resolve();
      await waitForSwap(container);
      await waitFor(() =>
        expect(
          container.querySelector("[data-reader-page-total]"),
        ).toHaveTextContent("/ 10"),
      );
      expect(pageInput().value).toBe("10");
      expect(screen.queryByAltText("Page 100 of 100")).toBeNull();
    },
  );

  readerTest(
    "clamps a titled catalogue using an id the list actually contains",
    async () => {
      pdf.numPages = 10;
      const documentGate = pdf.gate();
      pdf.documentGate = documentGate;
      const { container } = renderReader({
        source: titledSource(),
        initialPageId: "200",
        citedPageId: "200",
        layout: "paged",
      });

      expect(await screen.findByAltText("Page 20 of 20")).toBeInTheDocument();
      expect(pageInput().value).toBe("20");

      documentGate.resolve();
      await waitForSwap(container);
      // The last retained page is the 10th titled entry, id "100", not the
      // ordinal string "10" that no page in this catalogue owns.
      await waitFor(() => expect(pageInput().value).toBe("10"));
      expect(
        container.querySelector("[data-reader-page-total]"),
      ).toHaveTextContent("/ 10");
    },
  );

  readerTest("settles a stale page on the last id the PDF keeps", async () => {
    pdf.numPages = 10;
    const documentGate = pdf.gate();
    pdf.documentGate = documentGate;
    const onPageChange = vi.fn();
    const source = titledSource();
    const { container, rerender } = render(
      readerElement({
        source,
        initialPageId: "200",
        layout: "paged",
        onPageChange,
      }),
    );

    // The catalogue identifies its pages as 10, 20, … 200, so ?page=200 is its
    // twentieth page. Until PDF.js says how many pages exist, the reader keeps
    // the requested URL and does not rewrite it to a guess.
    expect(await screen.findByAltText("Page 20 of 20")).toBeInTheDocument();
    expect(onPageChange).not.toHaveBeenCalled();

    documentGate.resolve();
    await waitForSwap(container);
    // The document stops at ten pages: the position moves to the tenth titled
    // page (id 100), and only now does the URL follow it.
    await waitFor(() => expect(pageInput().value).toBe("10"));
    expect(onPageChange).toHaveBeenLastCalledWith("100");

    // Back/forward to ?page=1, then to the stale ?page=200 again. The count is
    // known on this pass, so the request is settled before it reaches the page
    // list: the ordinal "10" names page one here, not the last kept page.
    rerender(
      readerElement({
        source,
        initialPageId: "1",
        layout: "paged",
        onPageChange,
      }),
    );
    await waitFor(() => expect(pageInput().value).toBe("1"));

    onPageChange.mockClear();
    rerender(
      readerElement({
        source,
        initialPageId: "200",
        layout: "paged",
        onPageChange,
      }),
    );
    await waitFor(() => expect(pageInput().value).toBe("10"));
    // The address bar is the source of truth for this pass, so following it
    // does not push a new URL; what matters is that it resolved to page ten
    // rather than to the first page that happens to own the id "10".
    expect(onPageChange).not.toHaveBeenCalled();
  });
});
