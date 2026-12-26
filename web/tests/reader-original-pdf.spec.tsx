// MIT-licensed project file (not derived from DeepTutor sources).
import {
  act,
  configure,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, vi } from "vitest";

import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { initI18n } from "@/i18n/init";
import { apiUrl } from "@/lib/api";
import {
  encodeReaderBookId,
  ExistingApiReaderDataSource,
  type CatalogBookRecord,
  type ReaderDataSource,
} from "@/lib/reader";
import { readerTest, settleReaderPages } from "./helpers/reader";

initI18n("en");
configure({ asyncUtilTimeout: 5000 });
vi.setConfig({ testTimeout: 15000 });

type Gate = { promise: Promise<void>; resolve: () => void };

const pdf = vi.hoisted(() => {
  function gate() {
    let resolve: () => void = () => undefined;
    const promise = new Promise<void>((done) => {
      resolve = done;
    });
    return { promise, resolve };
  }
  return {
    /** Every getDocument() call, so the exact URL and options are inspectable. */
    documents: [] as Array<Record<string, unknown>>,
    fail: false,
    getPage: [] as number[],
    rendered: [] as number[],
    cancelled: 0,
    /** PDF.js's real page count, independent of the catalogue metadata. */
    numPages: 20,
    /** Holding this keeps the document from opening, as on a slow link. */
    documentGate: null as Gate | null,
    /** A per-page hold lets a test prove the swap waits for the canvas. */
    renderGates: new Map<number, Gate>(),
    gate,
  };
});

// Replace PDF.js at the loader boundary only. page-view/ stays
// real, so the test exercises the same windowing, paint signal and page
// rendering the reader uses.
// The file is fetched part by part before pdf.js sees it; `page-view.spec.tsx` covers that.
vi.mock("@/page-view/pdf-file", () => ({
  openFile: async (_pdfjs: unknown, url: string) => ({
    source: { url }, isMissing: () => false, again() {},
  }),
}));

vi.mock("@/page-view/pdfjs", () => ({
  outputScale: () => 2,
  pdfjsWasmUrl: () => "/pdfjs/wasm/",
  pdfjsCMapUrl: () => "/pdfjs/cmaps/",
  loadPdfjs: async () => ({
    getDocument: (options: Record<string, unknown>) => {
      pdf.documents.push(options);
      const document = {
        numPages: pdf.numPages,
        getPage: async (locator: number) => {
          pdf.getPage.push(locator);
          return {
            cleanup: async () => undefined,
            getViewport: ({ scale }: { scale: number }) => ({
              width: 600 * scale,
              height: 800 * scale,
            }),
            render: () => {
              pdf.rendered.push(locator);
              const held = pdf.renderGates.get(locator);
              return {
                promise: held ? held.promise : Promise.resolve(),
                cancel: () => {
                  pdf.cancelled += 1;
                },
              };
            },
            getTextContent: async () => ({ items: [] }),
          };
        },
      };
      return {
        destroy: async () => undefined,
        promise: pdf.fail
          ? Promise.reject(new Error("not a PDF"))
          : pdf.documentGate
            ? pdf.documentGate.promise.then(() => document)
            : Promise.resolve(document),
      };
    },
    TextLayer: class {
      async render() {}
      cancel() {}
    },
  }),
}));

const BOOK_ID = encodeReaderBookId("books", "unit/source.pdf");
const PAGE_COUNT = 20;

const PDF_RECORD: CatalogBookRecord = {
  kbName: "books",
  documentKey: "unit/source.pdf",
  title: "合成 PDF",
  authors: [],
  language: null,
  pageCount: PAGE_COUNT,
};

const CATALOG = {
  kb_name: "books",
  document_key: "unit/source.pdf",
  page_count: PAGE_COUNT,
  source: "tree_catalog",
  truncated: false,
  sections: [
    { title: "第一章 起点", level: 1, start_page: 1, end_page: 11 },
    { title: "第一节 概念", level: 2, start_page: 1, end_page: 5 },
    { title: "第二章 进阶", level: 1, start_page: 12, end_page: PAGE_COUNT },
  ],
};

function sourceFor(
  record: CatalogBookRecord,
  catalog: unknown = CATALOG,
): ExistingApiReaderDataSource {
  return new ExistingApiReaderDataSource(
    async () => record,
    async () => catalog,
  );
}

/** A source whose page list carries its own ids and titles. */
function titledSource(): ReaderDataSource {
  const pages = Array.from({ length: 20 }, (_, index) => ({
    id: String((index + 1) * 10),
    title: `Section ${index + 1}`,
    chapterId: "chapter-1",
    chapterTitle: "Chapter one",
    index,
  }));
  return {
    getBook: async (bookId) => ({
      id: bookId,
      title: "Titled catalogue",
      originalPdfUrl: apiUrl(
        "/api/knowledge-bases/books/files/unit/source.pdf",
      ),
    }),
    getToc: async (bookId) => ({ bookId, pages }),
    getPage: async (bookId, pageId) => {
      const ref = pages.find((page) => page.id === pageId);
      if (!ref) throw new Error(`Page ${pageId} not found`);
      return {
        ...ref,
        bookId,
        quality: "missing" as const,
        blocks: [],
        imageUrl: apiUrl(
          `/api/knowledge-bases/books/source-page?source_path=unit%2Fsource.pdf&page=${ref.id}`,
        ),
      };
    },
  };
}

interface ReaderOptions {
  source?: ReaderDataSource;
  bookId?: string;
  initialPageId?: string;
  citedPageId?: string;
  mode?: "reflow" | "original";
  layout?: "scroll" | "paged";
  compact?: boolean;
  onPageChange?: (pageId: string) => void;
}

function readerElement(options: ReaderOptions = {}) {
  return (
    <ReaderScreen
      bookId={options.bookId ?? BOOK_ID}
      dataSource={options.source ?? sourceFor(PDF_RECORD)}
      initialPageId={options.initialPageId}
      citedPageId={options.citedPageId}
      userId="learner-1"
      compact={options.compact}
      modeStore={{
        load: () => options.mode ?? "original",
        save: () => undefined,
      }}
      layoutStore={{
        load: () => options.layout ?? "scroll",
        save: () => undefined,
      }}
      positionStore={{ load: () => null, save: () => undefined }}
      fontSizeStore={{ load: () => 100, save: () => undefined }}
      onPageChange={options.onPageChange}
    />
  );
}

function renderReader(options: ReaderOptions = {}) {
  return render(readerElement(options));
}

async function waitForPdfDocument() {
  await waitFor(() => expect(pdf.documents).toHaveLength(1));
  return pdf.documents[0];
}

function pageImage(label = "Page 1 of 20") {
  return screen.queryByAltText(label);
}

/** The page-image overlay is gone only after the PDF handoff. */
async function waitForSwap(container: HTMLElement) {
  await waitFor(() =>
    expect(container.querySelector("[data-reader-scroll]")).toBeNull(),
  );
  expect(container.querySelector("[data-reader-pdf-surface]")).not.toBeNull();
}

function pageInput(): HTMLInputElement {
  return screen.getByLabelText("Page number") as HTMLInputElement;
}

function pdfPage(container: HTMLElement, locator = 1): HTMLElement {
  const page = container.querySelector<HTMLElement>(
    `[data-reader-pdf-surface] [data-reader-unit="${locator}"]`,
  );
  if (!page) throw new Error(`PDF page ${locator} is not rendered`);
  return page;
}

function pdfCanvas(container: HTMLElement, locator = 1): HTMLCanvasElement {
  const canvas = pdfPage(container, locator).querySelector("canvas");
  if (!canvas) throw new Error(`PDF page ${locator} has no canvas`);
  return canvas;
}

function zoomValue(): Element | null {
  return document.querySelector("[data-reader-zoom-value]");
}

function rect(top: number, height: number, width = 600): DOMRect {
  return new DOMRect(0, top, width, height);
}

/**
 * Give the PDF surface real geometry. jsdom reports every box as 0x0, so the
 * visible-page measurement would otherwise never leave page one. Page heights
 * come from the widths/fallback ratios the real components rendered.
 */
function stubPdfGeometry(container: HTMLElement) {
  const surface = container.querySelector<HTMLElement>(
    "[data-reader-pdf-surface]",
  );
  if (!surface) throw new Error("PDF surface is missing");
  const pages = Array.from(
    surface.querySelectorAll<HTMLElement>("[data-reader-unit]"),
  );
  const metrics = new Map<
    HTMLElement,
    { top: number; width: number; height: number }
  >();
  let top = 16;
  for (const page of pages) {
    const width = Number.parseFloat(page.style.width) || 240;
    const height = Number.parseFloat(page.style.height) || 320;
    metrics.set(page, { top, width, height });
    top += height + 16;
  }

  let scrollTop = 0;
  Object.defineProperty(surface, "scrollTop", {
    configurable: true,
    get: () => scrollTop,
    set: (value: number) => {
      scrollTop = Math.max(0, value);
    },
  });
  vi.spyOn(surface, "getBoundingClientRect").mockReturnValue(rect(0, 500));
  for (const [page, box] of metrics) {
    vi.spyOn(page, "getBoundingClientRect").mockImplementation(() =>
      rect(box.top - scrollTop, box.height, box.width),
    );
  }

  return {
    surface,
    pageTop(locator: number): number {
      const page = pages.find(
        (element) => element.dataset.readerUnit === String(locator),
      );
      if (!page) throw new Error(`PDF page ${locator} is not laid out`);
      return metrics.get(page)!.top;
    },
    async scrollTo(locator: number): Promise<void> {
      scrollTop = this.pageTop(locator);
      await act(async () => {
        fireEvent.scroll(surface);
        await new Promise<void>((resolve) =>
          window.requestAnimationFrame(() => resolve()),
        );
      });
    },
  };
}

/** A phone viewport, matching the app's 768px drawer breakpoint. */
function usePhoneViewport(): void {
  Object.defineProperty(window, "matchMedia", {
    configurable: true,
    value: (query: string) => ({
      matches: query.includes("max-width: 767px"),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }),
  });
}

beforeEach(() => {
  pdf.documents.length = 0;
  pdf.getPage.length = 0;
  pdf.rendered.length = 0;
  pdf.cancelled = 0;
  pdf.numPages = 20;
  pdf.fail = false;
  pdf.documentGate = null;
  pdf.renderGates.clear();
  // page-view/ measures its own width with ResizeObserver.
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("reader original view for PDF books", () => {
  readerTest("shows the page image first while PDF.js loads in the background", async () => {
    const documentGate = pdf.gate();
    pdf.documentGate = documentGate;
    const { container } = renderReader();

    // The existing page-image route is on screen before the PDF can open.
    const image = await screen.findByAltText("Page 1 of 20");
    expect(image.getAttribute("src")).toBe(
      apiUrl(
        "/api/knowledge-bases/books/source-page?source_path=unit%2Fsource.pdf&page=1",
      ),
    );
    expect(container.querySelector("[data-reader-pdf-surface]")).not.toBeNull();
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
  });

  readerTest("opens the raw KB file with the measured range-friendly options", async () => {
    renderReader();
    const options = await waitForPdfDocument();

    // Assert the exact request URL: a substring also matches a wrong prefix.
    expect(options.url).toBe(
      apiUrl("/api/knowledge-bases/books/files/unit/source.pdf"),
    );
    // 8 KB ranges (5–6 s to page 1) instead of PDF.js's 64 KB
    // default (11–12 s on the same large scan), with no read-ahead.
    expect(options.rangeChunkSize).toBe(8192);
    expect(options.disableAutoFetch).toBe(true);
    expect(options.disableStream).toBe(true);
    await settleReaderPages();
  });

  readerTest("reads a PDF that has an opening index in larger parts", async () => {
    vi.stubGlobal("fetch", async () =>
      new Response("%", { status: 206, headers: { "x-opening-index": "v1" } }));
    try {
      renderReader();
      const options = await waitForPdfDocument();
      expect(options.url).toBe(
        apiUrl("/api/knowledge-bases/books/files/unit/source.pdf?opening_index=v1"),
      );
      expect(options.rangeChunkSize).toBe(65536);
      await settleReaderPages();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  readerTest("opens a raw PDF whose path has spaces and special characters", async () => {
    const documentKey = "unit/第一 章 (draft) & notes.pdf";
    renderReader({
      source: sourceFor(
        { ...PDF_RECORD, documentKey },
        { ...CATALOG, document_key: documentKey },
      ),
      bookId: encodeReaderBookId("books", documentKey),
    });

    const options = await waitForPdfDocument();
    // Each path segment is percent-encoded: a literal space here would be
    // truncated by a `new URL()` consumer and split by proxy logs, and a bare
    // `&` would turn the rest of the file name into a query parameter.
    expect(options.url).toBe(
      apiUrl(
        "/api/knowledge-bases/books/files/unit/%E7%AC%AC%E4%B8%80%20%E7%AB%A0%20(draft)%20%26%20notes.pdf",
      ),
    );
    expect(String(options.url)).not.toContain(" ");
    await settleReaderPages();
  });

  readerTest("keeps the reader column's keyboard semantics and focus across the handoff", async () => {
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
  });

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

  readerTest("zooms the PDF page with ctrl+wheel after the handoff", async () => {
    const { container } = renderReader();
    await screen.findByAltText("Page 1 of 20");
    await waitForSwap(container);

    const surface = container.querySelector<HTMLElement>(
      "[data-reader-pdf-surface]",
    );
    if (!surface) throw new Error("PDF surface is missing");
    await waitFor(() => expect(pdfCanvas(container).style.width).toBe("240px"));

    // The reader consumes the gesture instead of letting the browser zoom.
    expect(
      fireEvent.wheel(surface, { deltaY: -100, ctrlKey: true }),
    ).toBe(false);
    expect(zoomValue()).toHaveTextContent("125%");
    await waitFor(() => expect(pdfCanvas(container).style.width).toBe("300px"));

    // A plain wheel still belongs to scrolling, not zoom.
    expect(fireEvent.wheel(surface, { deltaY: -100 })).toBe(true);
    expect(zoomValue()).toHaveTextContent("125%");
    expect(pdfCanvas(container).style.width).toBe("300px");
  });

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

  readerTest("keeps the zoom chosen on the page images through the handoff", async () => {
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
    const column = document.querySelector<HTMLElement>("[data-reader-column]");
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
  });

  readerTest("keeps following the PDF after a jump to the page already showing", async () => {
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
  });

  readerTest("uses PDF.js's page count when the catalogue omits page_count", async () => {
    const record: CatalogBookRecord = { ...PDF_RECORD, pageCount: null };
    const catalog = { ...CATALOG, page_count: null, sections: [] };
    const { container } = renderReader({
      source: sourceFor(record, catalog),
      layout: "paged",
    });

    await waitForSwap(container);
    await waitFor(() =>
      expect(container.querySelector("[data-reader-page-total]")).toHaveTextContent(
        "/ 20",
      ),
    );
    // The PDF renders past the catalogue's one-page list, and the reader can
    // navigate to that last page instead of stopping at page one.
    expect(pdfPage(container, 20)).toBeInTheDocument();
  });

  readerTest("clamps a jump past the PDF's real last page and keeps following it", async () => {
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
    expect(
      screen.getByRole("button", { name: "Next page" }),
    ).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(pageInput().value).toBe("10");
    // A typed page past the end clamps to the last real page, not to nothing.
    const input = pageInput();
    fireEvent.change(input, { target: { value: "20" } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(pageInput().value).toBe("10");
  });

  readerTest("trims a deep link that inflated the page list past the PDF", async () => {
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
  });

  readerTest("clamps a titled catalogue using an id the list actually contains", async () => {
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
  });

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

  readerTest("re-renders only pages near the viewport when zoom changes", async () => {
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
  });

  readerTest("cancels an in-flight page render when the zoom changes again", async () => {
    const { container } = renderReader();
    await screen.findByAltText("Page 1 of 20");
    await waitForSwap(container);
    await waitFor(() => expect(pdfCanvas(container).style.width).toBe("240px"));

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
  });

  readerTest("carries the in-page position from the image column into the PDF", async () => {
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
  });

  readerTest("keeps the page at the top of the column when the handoff starts there", async () => {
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
  });

  readerTest("aligns the PDF page with the visible content below a cited header", async () => {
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
      throw new Error("The cited page must render both its header and the PDF");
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
  });

  readerTest("honours a scroll-mode deep link while the PDF is still loading", async () => {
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
        if (this instanceof HTMLElement && this.hasAttribute("data-reader-scroll")) {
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
        Object.defineProperty(Element.prototype, "scrollTo", originalScrollTo);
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
  });

  readerTest("returns to the PDF's page when switching back to reflow", async () => {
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
        if (this instanceof HTMLElement && this.dataset.readerPageId === "5") {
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
        Object.defineProperty(Element.prototype, "scrollTo", originalScrollTo);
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
  });

  readerTest("swaps only after the current page's canvas has painted", async () => {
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
  });

  readerTest("navigation during the page-image phase carries into the PDF", async () => {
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
  });

  readerTest("a citation jump lands on the cited page in both phases", async () => {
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
  });

  readerTest("a TOC entry drives the page images and then the PDF page", async () => {
    const user = userEvent.setup();
    const documentGate = pdf.gate();
    pdf.documentGate = documentGate;
    const { container } = renderReader({ initialPageId: "1", layout: "paged" });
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
  });

  readerTest("the original view offers no image copy or save actions in either state", async () => {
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
  });

  readerTest("a compact side-panel reader follows the same page through the swap", async () => {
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
  });

  readerTest("a phone reader follows the same page through the swap", async () => {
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
  });
});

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

  readerTest("a PDF that cannot be opened stays on page images without an error", async () => {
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
  });

  readerTest("says in the console why a PDF gave way to page images", async () => {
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
        expect(container.querySelector("[data-reader-pdf-surface]")).toBeNull(),
      );
    } finally {
      warn.mockRestore();
    }
    await settleReaderPages();
  });

  readerTest("names the page that could not be shown, and Retry draws it", async () => {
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
  });

  readerTest("a PDF that never answers falls back to page images after 30 s", async () => {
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
      expect(container.querySelector("[data-reader-pdf-surface]")).not.toBeNull();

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
  });
});
