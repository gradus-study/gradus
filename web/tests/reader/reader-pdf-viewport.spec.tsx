// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, vi } from "vitest";
import { readerTest } from "../helpers/reader";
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

const {
  pageImage,
  pageInput,
  pdfCanvas,
  pdfPage,
  rect,
  renderReader,
  stubPdfGeometry,
  waitForSwap,
} = createPdfReaderHelpers(pdf);

setupPdfHooks(pdf);

describe("reader original view for PDF books", () => {
  readerTest(
    "re-renders only pages near the viewport when zoom changes",
    async () => {
      const { container } = renderReader();
      await screen.findByAltText("Page 1 of 20");
      await waitForSwap(container);
      await waitFor(() => expect(pdf.rendered).toContain(1));

      pdf.rendered.length = 0;
      fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
      await waitFor(() => expect(pdfPage(container).style.width).toBe("300px"));
      await waitFor(() => expect(pdf.rendered).toContain(1));

      // Page 1 is on screen and page 2 is the render buffer; nothing further.
      expect(pdf.rendered.every((locator) => locator <= 2)).toBe(true);
      expect(pdf.rendered).not.toContain(3);
    },
  );

  readerTest(
    "cancels an in-flight page render when the zoom changes again",
    async () => {
      const { container } = renderReader();
      await screen.findByAltText("Page 1 of 20");
      await waitForSwap(container);
      await waitFor(() =>
        expect(pdfCanvas(container).style.width).toBe("240px"),
      );

      const held = pdf.gate();
      pdf.renderGates.set(1, held);
      pdf.rendered.length = 0;
      fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
      await waitFor(() => expect(pdf.rendered).toContain(1));

      const cancelledBefore = pdf.cancelled;
      fireEvent.click(screen.getByRole("button", { name: "Zoom out" }));
      await waitFor(() =>
        expect(pdf.cancelled).toBeGreaterThan(cancelledBefore),
      );
      await waitFor(() => expect(pdfPage(container).style.width).toBe("240px"));
      held.resolve();
    },
  );

  readerTest(
    "carries the in-page position from the image column into the PDF",
    async () => {
      const firstPaint = pdf.gate();
      pdf.renderGates.set(1, firstPaint);
      const { container } = renderReader({ layout: "paged" });

      await screen.findByAltText("Page 1 of 20");
      await waitFor(() => expect(pdf.rendered).toContain(1));
      const imageScroller = container.querySelector<HTMLElement>(
        "[data-reader-scroll]",
      );
      const pdfScroller = container.querySelector<HTMLElement>(
        "[data-reader-pdf-surface]",
      );
      const imagePage = imageScroller?.querySelector<HTMLElement>(
        '[data-reader-page-id="1"]',
      );
      const pdfPage = pdfScroller?.querySelector<HTMLElement>(
        '[data-reader-unit="1"]',
      );
      if (!imageScroller || !pdfScroller || !imagePage || !pdfPage) {
        throw new Error("Both renderers must be present before the handoff");
      }

      // The image column is a quarter of the way into its page; the PDF starts a
      // tenth of the way into the same page. The handoff must move the PDF down
      // by the remaining 15% of the page so the reader keeps their line.
      vi.spyOn(imageScroller, "getBoundingClientRect").mockReturnValue(
        rect(0, 600),
      );
      vi.spyOn(imagePage, "getBoundingClientRect").mockReturnValue(
        rect(-200, 800),
      );
      vi.spyOn(pdfScroller, "getBoundingClientRect").mockReturnValue(
        rect(0, 500),
      );
      vi.spyOn(pdfPage, "getBoundingClientRect").mockReturnValue(
        rect(-100, 1000),
      );
      pdfScroller.scrollTop = 50;

      firstPaint.resolve();
      await waitForSwap(container);
      expect(pdfScroller.scrollTop).toBe(200);
    },
  );

  readerTest(
    "keeps the page at the top of the column when the handoff starts there",
    async () => {
      const firstPaint = pdf.gate();
      pdf.renderGates.set(1, firstPaint);
      const { container } = renderReader({ layout: "paged" });

      await screen.findByAltText("Page 1 of 20");
      await waitFor(() => expect(pdf.rendered).toContain(1));
      const imageScroller = container.querySelector<HTMLElement>(
        "[data-reader-scroll]",
      );
      const pdfScroller = container.querySelector<HTMLElement>(
        "[data-reader-pdf-surface]",
      );
      const imagePage = imageScroller?.querySelector<HTMLElement>(
        '[data-reader-page-id="1"]',
      );
      const pdfPage = pdfScroller?.querySelector<HTMLElement>(
        '[data-reader-unit="1"]',
      );
      if (!imageScroller || !pdfScroller || !imagePage || !pdfPage) {
        throw new Error("Both renderers must be present before the handoff");
      }

      // Both columns start at their scroll origin. The page slot and the PDF
      // page sit below the same header inset, so the handoff must leave the
      // PDF there too. Clamping the image fraction to zero instead scrolls the
      // PDF down by the inset and hides the first lines under the header.
      vi.spyOn(imageScroller, "getBoundingClientRect").mockReturnValue(
        rect(0, 600),
      );
      vi.spyOn(imagePage, "getBoundingClientRect").mockReturnValue(
        rect(76, 800),
      );
      vi.spyOn(pdfScroller, "getBoundingClientRect").mockReturnValue(
        rect(0, 500),
      );
      vi.spyOn(pdfPage, "getBoundingClientRect").mockReturnValue(
        rect(76, 1000),
      );
      pdfScroller.scrollTop = 0;

      firstPaint.resolve();
      await waitForSwap(container);
      expect(pdfScroller.scrollTop).toBe(0);
    },
  );

  readerTest(
    "aligns the PDF page with the visible content below a cited header",
    async () => {
      const firstPaint = pdf.gate();
      pdf.renderGates.set(1, firstPaint);
      const { container } = renderReader({
        citedPageId: "1",
        layout: "paged",
      });

      await screen.findByAltText("Page 1 of 20");
      await waitFor(() => expect(pdf.rendered).toContain(1));
      const imageScroller = container.querySelector<HTMLElement>(
        "[data-reader-scroll]",
      );
      const pdfScroller = container.querySelector<HTMLElement>(
        "[data-reader-pdf-surface]",
      );
      const imagePage = imageScroller?.querySelector<HTMLElement>(
        '[data-reader-page-id="1"]',
      );
      const imageHead = imagePage?.querySelector<HTMLElement>(
        ".tm-reader-original-head",
      );
      const pdfPage = pdfScroller?.querySelector<HTMLElement>(
        '[data-reader-unit="1"]',
      );
      if (
        !imageScroller ||
        !pdfScroller ||
        !imagePage ||
        !imageHead ||
        !pdfPage
      ) {
        throw new Error(
          "The cited page must render both its header and the PDF",
        );
      }

      // The image slot is a quarter of the way into the page, but its first
      // visible content starts 28 px lower because the "Cited page" header sits
      // above the scan. The PDF has no such header, so it must carry the extra
      // offset into its own scroll position.
      vi.spyOn(imageScroller, "getBoundingClientRect").mockReturnValue(
        rect(0, 600),
      );
      vi.spyOn(imagePage, "getBoundingClientRect").mockReturnValue(
        rect(-200, 800),
      );
      vi.spyOn(imageHead, "getBoundingClientRect").mockReturnValue(
        rect(-200, 28),
      );
      vi.spyOn(pdfScroller, "getBoundingClientRect").mockReturnValue(
        rect(0, 500),
      );
      vi.spyOn(pdfPage, "getBoundingClientRect").mockReturnValue(
        rect(-100, 1000),
      );
      pdfScroller.scrollTop = 50;

      firstPaint.resolve();
      await waitForSwap(container);
      expect(pdfScroller.scrollTop).toBe(165);
    },
  );

  readerTest(
    "honours a scroll-mode deep link while the PDF is still loading",
    async () => {
      const scrollTo = vi.fn();
      const originalScrollTo = Object.getOwnPropertyDescriptor(
        Element.prototype,
        "scrollTo",
      );
      const originalRect = Object.getOwnPropertyDescriptor(
        Element.prototype,
        "getBoundingClientRect",
      );
      Object.defineProperty(Element.prototype, "scrollTo", {
        configurable: true,
        writable: true,
        value: scrollTo,
      });
      // jsdom reports every box as 0x0. Give the target page a real offset so
      // the assertion names the page it scrolled to, not merely any scroll.
      Object.defineProperty(Element.prototype, "getBoundingClientRect", {
        configurable: true,
        writable: true,
        value(this: Element) {
          if (
            this instanceof HTMLElement &&
            this.dataset.readerPageId === "7"
          ) {
            return rect(432, 800);
          }
          if (
            this instanceof HTMLElement &&
            this.hasAttribute("data-reader-scroll")
          ) {
            return rect(0, 600);
          }
          return rect(0, 0);
        },
      });
      const documentGate = pdf.gate();
      pdf.documentGate = documentGate;

      try {
        const { container } = renderReader({
          initialPageId: "7",
          citedPageId: "7",
          layout: "scroll",
        });

        expect(await screen.findByAltText("Page 7 of 20")).toBeInTheDocument();
        await waitFor(() =>
          expect(scrollTo).toHaveBeenCalledWith({ top: 432 }),
        );
        expect(scrollTo.mock.contexts).toContain(
          container.querySelector("[data-reader-scroll]"),
        );
        // The page images are still the reading surface; the deep link did not
        // wait for the PDF to finish opening before scrolling.
        expect(pageImage("Page 7 of 20")).not.toBeNull();
      } finally {
        if (originalScrollTo) {
          Object.defineProperty(
            Element.prototype,
            "scrollTo",
            originalScrollTo,
          );
        } else {
          delete (Element.prototype as { scrollTo?: unknown }).scrollTo;
        }
        if (originalRect) {
          Object.defineProperty(
            Element.prototype,
            "getBoundingClientRect",
            originalRect,
          );
        } else {
          delete (Element.prototype as { getBoundingClientRect?: unknown })
            .getBoundingClientRect;
        }
        documentGate.resolve();
      }
    },
  );

  readerTest(
    "returns to the PDF's page when switching back to reflow",
    async () => {
      const { container } = renderReader();
      await waitForSwap(container);
      await waitFor(() => expect(pdf.rendered).toContain(1));

      const geometry = stubPdfGeometry(container);
      await geometry.scrollTo(5);
      await waitFor(() => expect(pageInput().value).toBe("5"));

      const scrollTo = vi.fn();
      const originalScrollTo = Object.getOwnPropertyDescriptor(
        Element.prototype,
        "scrollTo",
      );
      const originalRect = Object.getOwnPropertyDescriptor(
        Element.prototype,
        "getBoundingClientRect",
      );
      Object.defineProperty(Element.prototype, "scrollTo", {
        configurable: true,
        writable: true,
        value: scrollTo,
      });
      // jsdom reports every box as 0x0. Give page 5 and the reflow column their
      // real offsets; every other slot stays an empty box so the scroll tracker
      // does not report a page from the stub.
      Object.defineProperty(Element.prototype, "getBoundingClientRect", {
        configurable: true,
        writable: true,
        value(this: Element) {
          if (
            this instanceof HTMLElement &&
            this.dataset.readerPageId === "5"
          ) {
            return rect(432, 800);
          }
          if (
            this instanceof HTMLElement &&
            this.hasAttribute("data-reader-scroll")
          ) {
            return rect(0, 600);
          }
          return new DOMRect(0, 0, 0, 0);
        },
      });

      try {
        fireEvent.click(
          screen.getByRole("button", {
            name: "Current: original. Click to switch to reflowed.",
          }),
        );

        const reflowScroller = container.querySelector("[data-reader-scroll]");
        expect(reflowScroller).not.toBeNull();
        expect(
          container.querySelector('[data-reader-page-id="5"]'),
        ).not.toBeNull();
        // The remounted page column must open at page 5, not scrollTop 0. If it
        // starts at the top the tracker will overwrite the saved position with
        // page one on the learner's next scroll.
        await waitFor(() =>
          expect(scrollTo.mock.contexts).toContain(reflowScroller),
        );
        const call = scrollTo.mock.contexts.indexOf(reflowScroller);
        expect(scrollTo.mock.calls[call][0]).toEqual({ top: 432 });
        expect(pageInput().value).toBe("5");
      } finally {
        if (originalScrollTo) {
          Object.defineProperty(
            Element.prototype,
            "scrollTo",
            originalScrollTo,
          );
        } else {
          delete (Element.prototype as { scrollTo?: unknown }).scrollTo;
        }
        if (originalRect) {
          Object.defineProperty(
            Element.prototype,
            "getBoundingClientRect",
            originalRect,
          );
        } else {
          delete (Element.prototype as { getBoundingClientRect?: unknown })
            .getBoundingClientRect;
        }
      }
    },
  );

  readerTest(
    "swaps only after the current page's canvas has painted",
    async () => {
      const firstPaint = pdf.gate();
      pdf.renderGates.set(1, firstPaint);
      const { container } = renderReader();

      await screen.findByAltText("Page 1 of 20");
      await waitFor(() => expect(pdf.rendered).toContain(1));
      // Document open and canvas element are both present, but the render has
      // not resolved — the page image stays, so nothing flashes blank.
      expect(pageImage()).not.toBeNull();
      expect(container.querySelector("[data-reader-scroll]")).not.toBeNull();

      firstPaint.resolve();
      await waitForSwap(container);
      expect(pageImage()).toBeNull();
    },
  );
});
