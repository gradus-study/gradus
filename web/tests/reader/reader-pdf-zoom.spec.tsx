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

const { pageInput, pdfCanvas, pdfPage, renderReader, waitForSwap, zoomValue } =
  createPdfReaderHelpers(pdf);

setupPdfHooks(pdf);

describe("reader original view for PDF books", () => {
  readerTest(
    "keeps the reader column's keyboard semantics and focus across the handoff",
    async () => {
      const documentGate = pdf.gate();
      pdf.documentGate = documentGate;
      const { container } = renderReader();
      await screen.findByAltText("Page 1 of 20");

      const imageScroller = container.querySelector<HTMLElement>(
        "[data-reader-scroll]",
      );
      if (!imageScroller) throw new Error("image scroller is missing");
      // In scroll mode the focused column receives arrows and PageDown.
      imageScroller.focus();
      expect(document.activeElement).toBe(imageScroller);
      expect(imageScroller).toHaveAttribute("role", "region");
      expect(imageScroller).toHaveAttribute("aria-label", "合成 PDF");

      documentGate.resolve();
      await waitForSwap(container);

      // The PDF column replaces it and must stay a focusable labelled region,
      // including the focus the page-image column held.
      const pdfScroller = container.querySelector<HTMLElement>(
        "[data-reader-pdf-surface]",
      );
      if (!pdfScroller) throw new Error("PDF scroller is missing");
      expect(pdfScroller).toHaveAttribute("role", "region");
      expect(pdfScroller).toHaveAttribute("tabindex", "0");
      expect(pdfScroller).toHaveAttribute("aria-label", "合成 PDF");
      await waitFor(() => expect(document.activeElement).toBe(pdfScroller));
    },
  );

  readerTest("zooms the rendered PDF page after the handoff", async () => {
    const { container } = renderReader();
    await screen.findByAltText("Page 1 of 20");
    await waitForSwap(container);

    const page = pdfPage(container);
    const canvas = pdfCanvas(container);
    // jsdom has no layout, so the view falls back to its 240 px minimum fitted
    // width. The mocked 2x output scale doubles the bitmap.
    await waitFor(() => expect(canvas.style.width).toBe("240px"));
    expect(page.style.width).toBe("240px");
    expect(canvas.width).toBe(480);

    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    expect(zoomValue()).toHaveTextContent("125%");
    await waitFor(() => expect(page.style.width).toBe("300px"));
    // The canvas is re-rendered at the new scale, not CSS-stretched.
    expect(canvas.style.width).toBe("300px");
    expect(canvas.width).toBe(600);

    fireEvent.click(screen.getByRole("button", { name: "Zoom out" }));
    expect(zoomValue()).toHaveTextContent("100%");
    await waitFor(() => expect(page.style.width).toBe("240px"));
    expect(canvas.style.width).toBe("240px");
    expect(canvas.width).toBe(480);
  });

  readerTest(
    "zooms the PDF page with ctrl+wheel after the handoff",
    async () => {
      const { container } = renderReader();
      await screen.findByAltText("Page 1 of 20");
      await waitForSwap(container);

      const surface = container.querySelector<HTMLElement>(
        "[data-reader-pdf-surface]",
      );
      if (!surface) throw new Error("PDF surface is missing");
      await waitFor(() =>
        expect(pdfCanvas(container).style.width).toBe("240px"),
      );

      // The reader consumes the gesture instead of letting the browser zoom.
      expect(fireEvent.wheel(surface, { deltaY: -100, ctrlKey: true })).toBe(
        false,
      );
      expect(zoomValue()).toHaveTextContent("125%");
      await waitFor(() =>
        expect(pdfCanvas(container).style.width).toBe("300px"),
      );

      // A plain wheel still belongs to scrolling, not zoom.
      expect(fireEvent.wheel(surface, { deltaY: -100 })).toBe(true);
      expect(zoomValue()).toHaveTextContent("125%");
      expect(pdfCanvas(container).style.width).toBe("300px");
    },
  );

  readerTest("pans the zoomed PDF column with the middle button", async () => {
    const { container } = renderReader();
    await screen.findByAltText("Page 1 of 20");
    await waitForSwap(container);

    const surface = container.querySelector<HTMLElement>(
      "[data-reader-pdf-surface]",
    );
    if (!surface) throw new Error("PDF surface is missing");
    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    await waitFor(() => expect(pdfCanvas(container).style.width).toBe("300px"));

    // jsdom has no layout: declare the zoomed column scrollable and give the
    // pan gesture a starting offset.
    Object.defineProperty(surface, "scrollWidth", {
      configurable: true,
      value: 1000,
    });
    Object.defineProperty(surface, "clientWidth", {
      configurable: true,
      value: 600,
    });
    Object.defineProperty(surface, "scrollHeight", {
      configurable: true,
      value: 2000,
    });
    Object.defineProperty(surface, "clientHeight", {
      configurable: true,
      value: 800,
    });
    surface.scrollLeft = 300;
    surface.scrollTop = 900;

    fireEvent.pointerDown(surface, {
      button: 1,
      pointerType: "mouse",
      pointerId: 41,
      clientX: 100,
      clientY: 100,
    });
    fireEvent.pointerMove(surface, {
      pointerId: 41,
      clientX: 150,
      clientY: 130,
    });
    expect(surface.scrollLeft).toBe(250);
    expect(surface.scrollTop).toBe(870);
    fireEvent.pointerUp(surface, {
      pointerId: 41,
      clientX: 150,
      clientY: 130,
    });
  });

  readerTest(
    "keeps the zoom chosen on the page images through the handoff",
    async () => {
      const documentGate = pdf.gate();
      pdf.documentGate = documentGate;
      const { container } = renderReader({
        initialPageId: "4",
        citedPageId: "4",
        layout: "paged",
      });

      await screen.findByAltText("Page 4 of 20");
      fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
      expect(zoomValue()).toHaveTextContent("125%");
      const column = document.querySelector<HTMLElement>(
        "[data-reader-column]",
      );
      expect(column).toHaveAttribute("data-reader-zoom", "125");
      expect(column!.style.getPropertyValue("--reader-page-zoom")).toBe("1.25");

      documentGate.resolve();
      await waitForSwap(container);

      // The PDF was rendered at the same zoom underneath the page images, so the
      // handoff changes the renderer without changing the page's size or page.
      await waitFor(() => expect(pdfPage(container).style.width).toBe("300px"));
      expect(pdfCanvas(container, 4).style.width).toBe("300px");
      expect(zoomValue()).toHaveTextContent("125%");
      expect(pageInput().value).toBe("4");
      expect(pdf.rendered).toContain(4);
    },
  );
});
