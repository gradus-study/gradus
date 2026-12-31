// MIT-licensed project file (not derived from DeepTutor sources).
import {
  act,
  configure,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, vi } from "vitest";

import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { initI18n } from "@/i18n/init";
import { apiUrl } from "@/core/http/client";
import {
  encodeReaderBookId,
  ExistingApiReaderDataSource,
  type CatalogBookRecord,
  type ReaderDataSource,
  type ReaderAvailability,
} from "@/lib/reader";
import type { PdfTestState } from "./reader-pdf-mock";

initI18n("en");
configure({ asyncUtilTimeout: 5000 });
vi.setConfig({ testTimeout: 15000 });

export const BOOK_ID = encodeReaderBookId("books", "doc-source-1");
export const PAGE_COUNT = 20;

export const PDF_RECORD: CatalogBookRecord = {
  kbName: "books",
  documentKey: "unit/source.pdf",
  documentId: "doc-source-1",
  title: "合成 PDF",
  authors: [],
  language: null,
  pageCount: PAGE_COUNT,
};

export const CATALOG = {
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

export interface ReaderOptions {
  source?: ReaderDataSource;
  bookId?: string;
  initialPageId?: string;
  citedPageId?: string;
  mode?: "reflow" | "original";
  layout?: "scroll" | "paged";
  compact?: boolean;
  onPageChange?: (pageId: string) => void;
}

export function createPdfReaderHelpers(pdf: PdfTestState) {
  function sourceFor(
    record: CatalogBookRecord,
    catalog: unknown = CATALOG,
    availability?: ReaderAvailability,
  ): ExistingApiReaderDataSource {
    return new ExistingApiReaderDataSource(
      async () => record,
      async () => catalog,
      undefined,
      async () =>
        availability ??
        (record.documentKey.toLowerCase().endsWith(".pdf")
          ? { isPdf: true }
          : {}),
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
            `/api/knowledge-bases/books/source-page?document_id=doc-source-1&page=${ref.id}`,
          ),
        };
      },
    };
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

  return {
    sourceFor,
    titledSource,
    readerElement,
    renderReader,
    waitForPdfDocument,
    pageImage,
    waitForSwap,
    pageInput,
    pdfPage,
    pdfCanvas,
    zoomValue,
    rect,
    stubPdfGeometry,
    usePhoneViewport,
  };
}

export function setupPdfHooks(pdf: PdfTestState): void {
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
}
