// MIT-licensed project file (not derived from DeepTutor sources).
import { screen, waitFor } from "@testing-library/react";
import { describe, expect, vi } from "vitest";
import { apiUrl } from "@/core/http/client";
import { encodeReaderBookId } from "@/lib/reader";
import { readerTest, settleReaderPages } from "../helpers/reader";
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

const { pageImage, renderReader, sourceFor, waitForPdfDocument, waitForSwap } =
  createPdfReaderHelpers(pdf);

setupPdfHooks(pdf);

describe("reader original view for PDF books", () => {
  readerTest(
    "shows the page image first while PDF.js loads in the background",
    async () => {
      const documentGate = pdf.gate();
      pdf.documentGate = documentGate;
      const { container } = renderReader();

      // The existing page-image route is on screen before the PDF can open.
      const image = await screen.findByAltText("Page 1 of 20");
      expect(image.getAttribute("src")).toBe(
        apiUrl(
          "/api/knowledge-bases/books/source-page?document_id=doc-source-1&page=1",
        ),
      );
      expect(
        container.querySelector("[data-reader-pdf-surface]"),
      ).not.toBeNull();
      expect(container.querySelector("canvas")).toBeNull();
      expect(pdf.documents).toHaveLength(1);

      documentGate.resolve();
      await waitForSwap(container);
      expect(pageImage()).toBeNull();
      await waitFor(() =>
        expect(
          container.querySelector("[data-reader-pdf-surface] canvas"),
        ).not.toBeNull(),
      );
    },
  );

  readerTest(
    "opens the raw KB file with the measured range-friendly options",
    async () => {
      renderReader();
      const options = await waitForPdfDocument();

      // Assert the exact request URL: a substring also matches a wrong prefix.
      expect(options.url).toBe(
        apiUrl("/api/knowledge-bases/books/documents/doc-source-1/file"),
      );
      // 8 KB ranges (5–6 s to page 1) instead of PDF.js's 64 KB
      // default (11–12 s on the same large scan), with no read-ahead.
      expect(options.rangeChunkSize).toBe(8192);
      expect(options.disableAutoFetch).toBe(true);
      expect(options.disableStream).toBe(true);
      await settleReaderPages();
    },
  );

  readerTest(
    "reads a PDF that has an opening index in larger parts",
    async () => {
      vi.stubGlobal(
        "fetch",
        async () =>
          new Response("%", {
            status: 206,
            headers: { "x-opening-index": "v1" },
          }),
      );
      try {
        renderReader();
        const options = await waitForPdfDocument();
        expect(options.url).toBe(
          apiUrl(
            "/api/knowledge-bases/books/documents/doc-source-1/file?opening_index=v1",
          ),
        );
        expect(options.rangeChunkSize).toBe(65536);
        await settleReaderPages();
      } finally {
        vi.unstubAllGlobals();
      }
    },
  );

  readerTest(
    "opens a raw PDF whose path has spaces and special characters",
    async () => {
      const documentKey = "unit/第一 章 (draft) & notes.pdf";
      const documentId = "doc source & 1";
      renderReader({
        source: sourceFor(
          { ...PDF_RECORD, documentKey, documentId },
          { ...CATALOG, document_key: documentKey },
        ),
        bookId: encodeReaderBookId("books", documentKey),
      });

      const options = await waitForPdfDocument();
      // The document id is percent-encoded as one path segment: a literal space
      // or `&` would break URL parsing.
      expect(options.url).toBe(
        apiUrl(
          "/api/knowledge-bases/books/documents/doc%20source%20%26%201/file",
        ),
      );
      expect(String(options.url)).not.toContain(" ");
      await settleReaderPages();
    },
  );
});
