// MIT-licensed project file (not derived from DeepTutor sources).
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { describe, expect, vi } from "vitest";
import { apiUrl } from "@/core/http/client";
import { encodeReaderBookId, type CatalogBookRecord } from "@/lib/reader";
import { readerTest, settleReaderPages } from "../helpers/reader";
import {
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
  renderReader,
  sourceFor,
  stubPdfGeometry,
  waitForPdfDocument,
  waitForSwap,
} = createPdfReaderHelpers(pdf);

setupPdfHooks(pdf);

describe("reader original view fallbacks", () => {
  readerTest("a non-PDF raw file keeps the page-image view", async () => {
    const record: CatalogBookRecord = {
      ...PDF_RECORD,
      documentKey: "unit/source.epub",
    };
    renderReader({
      source: sourceFor(record),
      bookId: encodeReaderBookId("books", "unit/source.epub"),
      layout: "paged",
    });

    const image = await screen.findByAltText("Page 1 of 20");
    expect(image.getAttribute("src")).toBe(
      apiUrl(
        "/api/knowledge-bases/books/source-page?source_path=unit%2Fsource.epub&page=1",
      ),
    );
    expect(pdf.documents).toHaveLength(0);
    await settleReaderPages();
  });

  readerTest(
    "a PDF that cannot be opened stays on page images without an error",
    async () => {
      pdf.fail = true;
      const { container } = renderReader({ layout: "paged" });
      await waitForPdfDocument();

      const image = await screen.findByAltText("Page 1 of 20");
      expect(image).toBeInTheDocument();
      await waitFor(() =>
        expect(container.querySelector("[data-reader-pdf-surface]")).toBeNull(),
      );
      expect(container.querySelector("[data-reader-scroll]")).not.toBeNull();
      expect(
        screen.queryByText("This document could not be opened."),
      ).toBeNull();
      // The page images are now the permanent view, so their lightbox and the
      // copy/save actions must come back instead of disappearing with the PDF.
      fireEvent.click(
        await screen.findByRole("button", {
          name: "Page 1 of 20. Image viewer",
        }),
      );
      expect(
        await screen.findByRole("dialog", { name: "Image viewer" }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Copy image" }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Save image" }),
      ).toBeInTheDocument();
      await settleReaderPages();
    },
  );

  readerTest(
    "says in the console why a PDF gave way to page images",
    async () => {
      const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
      try {
        pdf.fail = true;
        const { container } = renderReader({ layout: "paged" });
        await waitFor(() =>
          expect(warn).toHaveBeenCalledWith(
            "[pdf] The document could not be opened",
            expect.objectContaining({ message: "not a PDF" }),
          ),
        );
        expect(warn).toHaveBeenCalledTimes(1);
        await waitFor(() =>
          expect(
            container.querySelector("[data-reader-pdf-surface]"),
          ).toBeNull(),
        );
      } finally {
        warn.mockRestore();
      }
      await settleReaderPages();
    },
  );

  readerTest(
    "names the page that could not be shown, and Retry draws it",
    async () => {
      const { container } = renderReader({ layout: "paged" });
      await waitForSwap(container);
      expect(screen.queryByRole("alert")).toBeNull();
      // Page 2 is drawn already, beside page 1.
      const broken = Promise.reject(new Error("no data"));
      broken.catch(() => undefined);
      pdf.renderGates.set(5, { promise: broken, resolve: () => undefined });
      await stubPdfGeometry(container).scrollTo(5);
      const notice = await screen.findByRole("alert");
      expect(notice).toHaveTextContent("Page 5 could not be shown.");
      expect(pdf.rendered.filter((locator) => locator === 5)).toHaveLength(1);
      pdf.renderGates.clear();
      fireEvent.click(within(notice).getByRole("button", { name: "Retry" }));
      await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
      expect(pdf.rendered.filter((locator) => locator === 5)).toHaveLength(2);
      await settleReaderPages();
    },
  );

  readerTest(
    "a PDF that never answers falls back to page images after 30 s",
    async () => {
      const pending: Array<() => void> = [];
      const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
      const realSetTimeout = window.setTimeout;
      const timeoutSpy = vi
        .spyOn(window, "setTimeout")
        .mockImplementation((handler, delay, ...args) => {
          if (delay === 30_000) {
            pending.push(() => {
              if (typeof handler === "function") handler(...args);
            });
            return 1 as unknown as ReturnType<typeof window.setTimeout>;
          }
          return realSetTimeout(
            handler,
            delay,
            ...args,
          ) as unknown as ReturnType<typeof window.setTimeout>;
        });
      try {
        pdf.documentGate = pdf.gate();
        const { container } = renderReader({ layout: "paged" });
        expect(await screen.findByAltText("Page 1 of 20")).toBeInTheDocument();
        await waitFor(() => expect(pending).toHaveLength(1));
        expect(
          container.querySelector("[data-reader-pdf-surface]"),
        ).not.toBeNull();

        act(() => pending[0]());
        await waitFor(() =>
          expect(
            container.querySelector("[data-reader-pdf-surface]"),
          ).toBeNull(),
        );
        expect(container.querySelector("[data-reader-scroll]")).not.toBeNull();
        expect(screen.queryByAltText("Page 1 of 20")).toBeInTheDocument();
        expect(warn).toHaveBeenCalledWith(
          "[reader] The PDF was not ready after 30 s; keeping the page images",
        );
      } finally {
        warn.mockRestore();
        timeoutSpy.mockRestore();
      }
      await settleReaderPages();
    },
  );
});
