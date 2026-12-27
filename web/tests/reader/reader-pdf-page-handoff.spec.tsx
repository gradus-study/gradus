// MIT-licensed project file (not derived from DeepTutor sources).
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, vi } from "vitest";
import { readerTest, settleReaderPages } from "../helpers/reader";
import { createPdfReaderHelpers, setupPdfHooks } from "../helpers/reader-pdf";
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

const { pageImage, pageInput, renderReader, usePhoneViewport, waitForSwap } =
  createPdfReaderHelpers(pdf);

setupPdfHooks(pdf);

describe("reader original view for PDF books", () => {
  readerTest(
    "navigation during the page-image phase carries into the PDF",
    async () => {
      const user = userEvent.setup();
      const firstPaint = pdf.gate();
      pdf.renderGates.set(1, firstPaint);
      const secondPaint = pdf.gate();
      pdf.renderGates.set(2, secondPaint);
      const { container } = renderReader({ layout: "paged" });

      await screen.findByAltText("Page 1 of 20");
      await user.click(screen.getByRole("button", { name: "Next page" }));

      // The page images moved to page 2 while the PDF is still behind them.
      expect(await screen.findByAltText("Page 2 of 20")).toBeInTheDocument();
      expect(pageInput().value).toBe("2");
      await waitFor(() => expect(pdf.getPage).toContain(2));
      expect(container.querySelector("[data-reader-scroll]")).not.toBeNull();

      // Page 1 finishing late must not hand over at the abandoned page.
      firstPaint.resolve();
      await waitFor(() => expect(pdf.rendered).toContain(2));
      expect(container.querySelector("[data-reader-scroll]")).not.toBeNull();

      secondPaint.resolve();
      await waitForSwap(container);
      expect(pageInput().value).toBe("2");
      expect(pageImage("Page 2 of 20")).toBeNull();
    },
  );

  readerTest(
    "a citation jump lands on the cited page in both phases",
    async () => {
      const documentGate = pdf.gate();
      pdf.documentGate = documentGate;
      const { container } = renderReader({
        initialPageId: "7",
        citedPageId: "7",
        layout: "paged",
      });

      expect(await screen.findByAltText("Page 7 of 20")).toBeInTheDocument();
      expect(pageInput().value).toBe("7");

      documentGate.resolve();
      await waitForSwap(container);
      await waitFor(() => expect(pdf.rendered).toContain(7));
      expect(pageInput().value).toBe("7");
      // Pages far from the viewport and the jump stay unrendered.
      expect(pdf.rendered).not.toContain(17);
      await settleReaderPages();
    },
  );

  readerTest(
    "a TOC entry drives the page images and then the PDF page",
    async () => {
      const user = userEvent.setup();
      const documentGate = pdf.gate();
      pdf.documentGate = documentGate;
      const { container } = renderReader({
        initialPageId: "1",
        layout: "paged",
      });
      await screen.findByAltText("Page 1 of 20");

      await user.click(
        screen.getByRole("button", { name: "Table of contents" }),
      );
      const drawer = await screen.findByRole("navigation");
      await user.click(
        within(drawer).getByRole("button", { name: "第二章 进阶" }),
      );

      expect(await screen.findByAltText("Page 12 of 20")).toBeInTheDocument();
      expect(pageInput().value).toBe("12");

      documentGate.resolve();
      await waitForSwap(container);
      await waitFor(() => expect(pdf.rendered).toContain(12));
      expect(pageInput().value).toBe("12");
      await settleReaderPages();
    },
  );

  readerTest(
    "the original view offers no image copy or save actions in either state",
    async () => {
      const documentGate = pdf.gate();
      pdf.documentGate = documentGate;
      const { container } = renderReader();
      await screen.findByAltText("Page 1 of 20");

      // Page-image phase: no lightbox trigger, no copy/save buttons.
      expect(screen.queryByRole("button", { name: "Copy image" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Save image" })).toBeNull();
      expect(container.querySelector("[data-reader-image]")).toBeNull();

      documentGate.resolve();
      await waitForSwap(container);
      expect(screen.queryByRole("button", { name: "Copy image" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Save image" })).toBeNull();
      expect(container.querySelector("[data-reader-image]")).toBeNull();
    },
  );

  readerTest(
    "a compact side-panel reader follows the same page through the swap",
    async () => {
      const documentGate = pdf.gate();
      pdf.documentGate = documentGate;
      const { container } = renderReader({
        compact: true,
        initialPageId: "4",
        citedPageId: "4",
        layout: "paged",
      });

      expect(await screen.findByAltText("Page 4 of 20")).toBeInTheDocument();
      expect(pageInput().value).toBe("4");

      documentGate.resolve();
      await waitForSwap(container);
      await waitFor(() => expect(pdf.rendered).toContain(4));
      expect(pageInput().value).toBe("4");
      await settleReaderPages();
    },
  );

  readerTest(
    "a phone reader follows the same page through the swap",
    async () => {
      usePhoneViewport();
      const documentGate = pdf.gate();
      pdf.documentGate = documentGate;
      const { container } = renderReader({
        initialPageId: "3",
        citedPageId: "3",
        layout: "paged",
      });

      expect(await screen.findByAltText("Page 3 of 20")).toBeInTheDocument();
      expect(pageInput().value).toBe("3");

      documentGate.resolve();
      await waitForSwap(container);
      await waitFor(() => expect(pdf.rendered).toContain(3));
      expect(pageInput().value).toBe("3");
      await settleReaderPages();
    },
  );
});
