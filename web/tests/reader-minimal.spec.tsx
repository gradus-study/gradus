// MIT-licensed project file (not derived from DeepTutor sources).
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { BookOpen } from "lucide-react";
import { useLayoutEffect, useRef } from "react";
import { afterEach, beforeEach, describe, expect, vi } from "vitest";

import ContextReferenceTree from "@/components/chat/home/ContextReferenceTree";
import { ChatMessageList } from "@/features/chat/messages";
import { PageTapZoneResolver } from "@/features/ui-layout/tm/reader/PageTapZones";
import {
  ReaderScreen,
  tocWithPageCount,
  tocWithRequestedPage,
} from "@/features/ui-layout/tm/reader/ReaderScreen";
import { initI18n } from "@/i18n/init";
import { readerPageRoute } from "@/lib/learning-routes";
import { isNativeSourcePageUrl } from "@/lib/mastery-source-pages";
import {
  decodeReaderBookId,
  encodeReaderBookId,
  createReaderDataSource,
  createThrottledCallback,
  ExistingApiReaderDataSource,
  LocalReaderFontSizeStore,
  LocalReaderLayoutStore,
  LocalReaderModeStore,
  LocalReaderPositionStore,
  resetPageGeometryCache,
  SynthReaderDataSource,
  type ReaderDataSource,
  type ReaderLayoutMode,
  type ReaderPage,
  type ReaderViewMode,
  type ReaderToc,
} from "@/lib/reader";
import { readerTest as it, settleReaderPages } from "./helpers/reader";

initI18n("en");

// Spies here sit on DOM prototypes (canvas, geometry, scrolling). A leaked
// one changes what the next test — or the next file in this worker — measures.
afterEach(() => {
  vi.restoreAllMocks();
});

const SYNTH_BOOK = "synth-lighthouse-notes";
const REFLOW_LABEL = "Current: reflowed. Click to switch to the original.";
const ORIGINAL_LABEL = "Current: original. Click to switch to reflowed.";
const SCROLL_LABEL = "Current: scrolling. Click to switch to one page at a time.";
const PAGED_LABEL = "Current: one page at a time. Click to switch to scrolling.";

/** The shared Tooltip renders its visible hint through a body portal. */
function visualTooltip(): HTMLElement | null {
  return document.body.querySelector('[role="tooltip"].fixed');
}

// jsdom does not implement `scrollIntoView`; tests that need it install their
// own and this restores whatever was there before.
const originalScrollIntoView = Object.getOwnPropertyDescriptor(
  Element.prototype,
  "scrollIntoView",
);

interface RenderReaderOptions {
  onPageChange?: (pageId: string) => void;
  layout?: ReaderLayoutMode;
  mode?: ReaderViewMode;
  userId?: string;
  dataSource?: ReaderDataSource;
}

function renderReader(initialPageId: string, options: RenderReaderOptions = {}) {
  const userId = options.userId ?? "learner-1";
  if (options.layout) new LocalReaderLayoutStore().save(userId, SYNTH_BOOK, options.layout);
  if (options.mode) new LocalReaderModeStore().save(userId, SYNTH_BOOK, options.mode);
  return render(
    <ReaderScreen
      bookId={SYNTH_BOOK}
      dataSource={options.dataSource ?? new SynthReaderDataSource()}
      initialPageId={initialPageId}
      userId={userId}
      onPageChange={options.onPageChange}
    />,
  );
}

type FakeObserverCallback = (entries: IntersectionObserverEntry[], observer: IntersectionObserver) => void;

/**
 * jsdom has no layout, so nothing can "scroll". This observer lets a test name
 * the page that now sits under the viewport's top edge; the reader's scroll
 * tracker and near-viewport loader both receive the same intersection.
 */
class FakeIntersectionObserver {
  static instances: FakeIntersectionObserver[] = [];

  private readonly targets = new Set<Element>();
  readonly root: Element | Document | null;
  readonly rootMargin: string;
  readonly thresholds: readonly number[] = [0];

  constructor(
    private readonly callback: FakeObserverCallback,
    options?: IntersectionObserverInit,
  ) {
    this.root = (options?.root as Element | Document | null) ?? null;
    this.rootMargin = options?.rootMargin ?? "0px";
    FakeIntersectionObserver.instances.push(this);
  }

  observe(target: Element): void {
    this.targets.add(target);
  }

  unobserve(target: Element): void {
    this.targets.delete(target);
  }

  disconnect(): void {
    this.targets.clear();
  }

  takeRecords(): IntersectionObserverEntry[] {
    return [];
  }

  emit(target: Element): void {
    if (!this.targets.has(target)) return;
    this.callback(
      [{ target, isIntersecting: true, intersectionRatio: 1 } as IntersectionObserverEntry],
      this as unknown as IntersectionObserver,
    );
  }
}

function pageElement(pageId: string): HTMLElement {
  const element = document.querySelector<HTMLElement>(
    `[data-reader-page-id="${pageId}"]`,
  );
  if (!element) throw new Error(`Page slot ${pageId} is not rendered`);
  return element;
}

/** Give the page slots real geometry so the tracker can measure the top edge. */
function positionPagesAt(pageId: string): void {
  const slots = Array.from(
    document.querySelectorAll<HTMLElement>("[data-reader-page-id]"),
  );
  const targetIndex = slots.findIndex(
    (element) => element.dataset.readerPageId === pageId,
  );
  if (targetIndex < 0) throw new Error(`Page slot ${pageId} is not rendered`);
  slots.forEach((element, index) => {
    const top = (index - targetIndex) * 1000;
    Object.defineProperty(element, "getBoundingClientRect", {
      configurable: true,
      value: () => ({
        x: 0,
        y: top,
        top,
        left: 0,
        right: 800,
        bottom: top + 900,
        width: 800,
        height: 900,
        toJSON: () => ({}),
      }),
    });
  });
}

/** The learner scrolls, and this page arrives under the top edge. */
function intersectPage(pageId: string): void {
  const element = pageElement(pageId);
  fireEvent.wheel(scrollContainer());
  positionPagesAt(pageId);
  act(() => {
    for (const observer of FakeIntersectionObserver.instances) observer.emit(element);
  });
}

function scrollContainer(): HTMLElement {
  const element = document.querySelector<HTMLElement>("[data-reader-scroll]");
  if (!element) throw new Error("Scroll container is not rendered");
  return element;
}

// jsdom has no layout: every element reports a 0x0 viewport and no overflow,
// so the pan hook would rightly treat the reader as unscrollable. Give the
// column a page larger than its viewport; scrollLeft/scrollTop stay writable,
// which is exactly how the hook moves the view.
function makeScrollable(element: HTMLElement): HTMLElement {
  const metrics = {
    scrollWidth: 1600,
    scrollHeight: 4800,
    clientWidth: 800,
    clientHeight: 600,
  };
  for (const [name, value] of Object.entries(metrics)) {
    Object.defineProperty(element, name, { configurable: true, get: () => value });
  }
  return element;
}

/** `fireEvent.auxClick` does not exist in this Testing Library build. */
function fireAuxClick(element: Element, button = 1): boolean {
  const event = new MouseEvent("auxclick", {
    bubbles: true,
    cancelable: true,
    button,
  });
  element.dispatchEvent(event);
  return !event.defaultPrevented;
}

/**
 * `useMiddleButtonPan` attaches its listeners in a passive effect that can land
 * after the first page renders; the heading appearing does not guarantee they
 * are in place. Probe the scrollable column with a middle click until the
 * listener cancels it, so the assertions below test the handler itself instead
 * of racing its effect. The probe has no side effects: the handler only
 * cancels the event.
 */
async function waitForMiddleButtonPan(element: HTMLElement): Promise<void> {
  await waitFor(() => {
    expect(fireAuxClick(element)).toBe(false);
  });
}

/**
 * The tracker attaches in a passive effect after the page column renders; a
 * heading appearing does not guarantee that effect has run yet.
 */
async function waitForPageTracker(): Promise<void> {
  await waitFor(() => {
    expect(
      FakeIntersectionObserver.instances.some(
        (observer) => observer.rootMargin === "0px",
      ),
    ).toBe(true);
  });
}

/**
 * `findByRole` can resolve in the commit that reveals the column, one step
 * ahead of the passive effects that attach the pointer listeners. Tests that
 * dispatch a pointer event right away flush those effects first.
 */
async function flushReaderEffects(): Promise<void> {
  await act(async () => {});
}

/**
 * The scroll tracker ignores measurements for ZOOM_GESTURE_SETTLE_MS after a
 * zoom gesture, comparing the current clock with the time of the gesture.
 * Move the clock past that boundary for one synchronous report instead of
 * sleeping through it: the condition is component state, not elapsed time.
 */
function afterZoomGestureSettled<T>(run: () => T): T {
  const realNow = Date.now;
  const clock = vi.spyOn(Date, "now").mockReturnValue(realNow() + 1000);
  try {
    return run();
  } finally {
    clock.mockRestore();
  }
}

function stubTapZoneWidth(element: HTMLElement, width: number): void {
  vi.spyOn(element, "getBoundingClientRect").mockReturnValue({
    x: 0,
    y: 0,
    top: 0,
    left: 0,
    right: width,
    bottom: 600,
    width,
    height: 600,
    toJSON: () => ({}),
  } as DOMRect);
}

class GalleryFixture {
  static svg(label: string): string {
    return `data:image/svg+xml,${encodeURIComponent(
      `<svg xmlns="http://www.w3.org/2000/svg" width="400" height="600"><text x="20" y="40">${label}</text></svg>`,
    )}`;
  }
}

/** jsdom never decodes images; give the load handler the size a browser would. */
function reportNaturalSize(
  image: HTMLImageElement,
  width: number,
  height: number,
): void {
  Object.defineProperty(image, "naturalWidth", {
    configurable: true,
    value: width,
  });
  Object.defineProperty(image, "naturalHeight", {
    configurable: true,
    value: height,
  });
  fireEvent.load(image);
}

/**
 * Three pages with one image each: an inline figure, a scanned page that has
 * no reflow at all, and another inline figure. That is exactly the order the
 * lightbox should present, whatever order the pages were loaded in.
 */
class GalleryReaderDataSource implements ReaderDataSource {
  async getBook() {
    return { id: "gallery-book", title: "图册" };
  }

  async getToc(): Promise<ReaderToc> {
    return {
      bookId: "gallery-book",
      pages: [
        {
          id: "g-p-1",
          title: "第一页",
          chapterId: "gallery-chapter",
          chapterTitle: "第一章",
          index: 0,
        },
        {
          id: "g-p-2",
          title: "扫描页",
          chapterId: "gallery-chapter",
          chapterTitle: "第一章",
          index: 1,
        },
        {
          id: "g-p-3",
          title: "第三页",
          chapterId: "gallery-chapter",
          chapterTitle: "第一章",
          index: 2,
        },
      ],
    };
  }

  async getPage(_bookId: string, pageId: string): Promise<ReaderPage> {
    const pages: Record<string, ReaderPage> = {
      "g-p-1": {
        id: "g-p-1",
        bookId: "gallery-book",
        title: "第一页",
        chapterId: "gallery-chapter",
        chapterTitle: "第一章",
        index: 0,
        quality: "ok",
        imageUrl: GalleryFixture.svg("PAGE ONE"),
        blocks: [
          {
            id: "g-b-1",
            html: `<p>正文前的句子。</p><img src="${GalleryFixture.svg("FIGURE A")}" alt="Figure A"><p>正文后的句子。</p>`,
          },
        ],
      },
      "g-p-2": {
        id: "g-p-2",
        bookId: "gallery-book",
        title: "扫描页",
        chapterId: "gallery-chapter",
        chapterTitle: "第一章",
        index: 1,
        quality: "missing",
        imageUrl: GalleryFixture.svg("PAGE TWO"),
        blocks: [],
      },
      "g-p-3": {
        id: "g-p-3",
        bookId: "gallery-book",
        title: "第三页",
        chapterId: "gallery-chapter",
        chapterTitle: "第一章",
        index: 2,
        quality: "ok",
        imageUrl: GalleryFixture.svg("PAGE THREE"),
        blocks: [
          {
            id: "g-b-3",
            html: `<img src="${GalleryFixture.svg("FIGURE B")}" alt="Figure B">`,
          },
        ],
      },
    };
    const page = pages[pageId];
    if (!page) throw new Error(`Page ${pageId} not found`);
    return { ...page, blocks: [...page.blocks] };
  }
}

describe("reader adapters", () => {
  it("selects the synthetic source only when asked", () => {
    expect(createReaderDataSource(new URLSearchParams("source=synth"))).toBeInstanceOf(
      SynthReaderDataSource,
    );
    expect(createReaderDataSource(new URLSearchParams(""))).toBeInstanceOf(
      ExistingApiReaderDataSource,
    );
  });

  it("maps the catalogue and native source-page route to reader pages", async () => {
    const load = vi.fn(async () => ({
      kbName: "math kb",
      documentKey: "unit/source.pdf",
      title: "线性代数",
      authors: ["作者"],
      language: "zh",
      pageCount: 24,
    }));
    const source = new ExistingApiReaderDataSource(load);
    const bookId = encodeReaderBookId("math kb", "unit/source.pdf");

    const book = await source.getBook(bookId);
    const toc = await source.getToc(bookId);
    const page = await source.getPage(bookId, "5");

    expect(decodeReaderBookId(bookId)).toEqual({
      kbName: "math kb",
      documentKey: "unit/source.pdf",
    });
    expect(book.title).toBe("线性代数");
    expect(book.authors).toEqual(["作者"]);
    expect(toc.pages).toHaveLength(24);
    expect(toc.pages.map((item) => item.id)).toEqual(
      Array.from({ length: 24 }, (_, index) => String(index + 1)),
    );
    expect(page.quality).toBe("missing");
    expect(page.blocks).toEqual([]);
    expect(page.index).toBe(4);
    expect(page.imageUrl).toContain(
      "/api/knowledge-bases/math%20kb/source-page?",
    );
    expect(page.imageUrl).toContain("source_path=unit%2Fsource.pdf");
    expect(page.imageUrl).toContain("page=5");
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("finds a catalogue row in the backend's response shape", async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL) => ({
      ok: true,
      json: async () => ({
        total: 1,
        offset: 0,
        limit: 200,
        items: [
          {
            book_id: "book:abc",
            kb_id: "kb-1",
            kb_name: "math kb",
            kb_source: "admin",
            document_key: "unit/source.pdf",
            file_name: "source.pdf",
            title: "线性代数",
            display_label: null,
            authors: ["作者"],
            language: "zh",
            kind: "book",
            page_count: 24,
            ocr: { state: "done" },
            indexed: true,
          },
        ],
        libraries: [],
        disciplines: [],
      }),
    }));
    vi.stubGlobal("fetch", fetchMock);
    try {
      const source = new ExistingApiReaderDataSource();
      const bookId = encodeReaderBookId("math kb", "unit/source.pdf");
      const book = await source.getBook(bookId);
      expect(book.title).toBe("线性代数");
      const lists = fetchMock.mock.calls
        .map(([url]) => String(url))
        .filter((url) => url.includes("/api/kb-catalog/books?"));
      expect(lists).toHaveLength(1);
      expect(lists[0]).toContain("limit=200");
      expect(await source.getToc(bookId)).toMatchObject({
        pages: expect.any(Array),
      });
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("keeps the full display label, including its subtitle", async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL) => ({
      ok: true,
      json: async () => ({
        total: 1,
        offset: 0,
        limit: 200,
        items: [
          {
            book_id: "book:main",
            kb_id: "kb-1",
            kb_name: "math kb",
            kb_source: "admin",
            document_key: "unit/main.pdf",
            file_name: "main.pdf",
            title: "Main",
            display_label: "Main: Subtitle",
            subtitle: "Subtitle",
            authors: [],
            language: "en",
            kind: "book",
            page_count: 10,
            ocr: { state: "done" },
            indexed: true,
          },
        ],
        libraries: [],
        disciplines: [],
      }),
    }));
    vi.stubGlobal("fetch", fetchMock);
    try {
      const source = new ExistingApiReaderDataSource();
      const book = await source.getBook(
        encodeReaderBookId("math kb", "unit/main.pdf"),
      );
      expect(book.title).toBe("Main: Subtitle");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("keeps one page when the catalogue has no page count, then extends to a cited page", () => {
    const toc: ReaderToc = {
      bookId: "book",
      pages: [],
    };
    const extended = tocWithRequestedPage(toc, "12");
    expect(extended.pages.map((page) => page.id)).toEqual(
      Array.from({ length: 12 }, (_, index) => String(index + 1)),
    );

    const titled: ReaderToc = {
      bookId: "book",
      pages: [
        {
          id: "1",
          title: "Opening",
          chapterId: "chapter-1",
          chapterTitle: "Chapter one",
          index: 0,
        },
      ],
    };
    expect(tocWithRequestedPage(titled, "12")).toBe(titled);
  });

  it("matches a page-only list to the PDF's real page count in both directions", () => {
    const pageOnly = (length: number): ReaderToc => ({
      bookId: "book",
      pages: Array.from({ length }, (_, index) => ({
        id: String(index + 1),
        title: "",
        chapterId: "",
        chapterTitle: "",
        index,
      })),
    });

    // A catalogue that omitted `page_count` lists one page; the PDF grows it.
    expect(tocWithPageCount(pageOnly(1), 20).pages).toHaveLength(20);
    expect(tocWithPageCount(pageOnly(1), 20).pages[19].id).toBe("20");

    // A catalogue that overstates the count, or a deep link that extended the
    // list, must shrink back to the document's last page — not keep phantom
    // pages the pager can never reach.
    expect(tocWithPageCount(pageOnly(20), 10).pages).toHaveLength(10);
    expect(tocWithPageCount(pageOnly(100), 10).pages[9]?.id).toBe("10");

    // A count that already matches is left as the same object.
    const matching = pageOnly(10);
    expect(tocWithPageCount(matching, 10)).toBe(matching);
    // Pages with their own identities are the catalogue's business.
    const titled: ReaderToc = {
      bookId: "book",
      pages: [
        {
          id: "1",
          title: "Opening",
          chapterId: "chapter-1",
          chapterTitle: "Chapter one",
          index: 0,
        },
      ],
    };
    expect(tocWithPageCount(titled, 10)).toBe(titled);
    // A titled catalogue that promises more pages than the PDF has loses the
    // phantom tail. Its own ids and titles survive; they are not renumbered.
    const titledLong: ReaderToc = {
      bookId: "book",
      pages: Array.from({ length: 4 }, (_, index) => ({
        id: String((index + 1) * 10),
        title: `Section ${index + 1}`,
        chapterId: "chapter-1",
        chapterTitle: "Chapter one",
        index,
      })),
    };
    const trimmedTitled = tocWithPageCount(titledLong, 2);
    expect(trimmedTitled.pages.map((page) => page.id)).toEqual(["10", "20"]);
    expect(trimmedTitled.pages[1].title).toBe("Section 2");
    // Extending a titled list would invent identities, so it stays untouched.
    expect(tocWithPageCount(titledLong, 6)).toBe(titledLong);
    // A nonsense count never mangles the list.
    const three = pageOnly(3);
    expect(tocWithPageCount(three, 0)).toBe(three);
    expect(tocWithPageCount(matching, Number.NaN)).toBe(matching);
  });

  it("trims catalog chapters and sections past the PDF's last page", () => {
    const toc: ReaderToc = {
      bookId: "book",
      pages: Array.from({ length: 20 }, (_, index) => ({
        id: String(index + 1),
        title: "",
        chapterId: "",
        chapterTitle: "",
        index,
      })),
      catalog: {
        truncated: false,
        pageCount: 20,
        chapters: [
          {
            id: "catalog-chapter-0",
            title: "Chapter one",
            startPage: 1,
            endPage: 11,
            sections: [
              { id: "s-0", title: "Opening", page: 1 },
              { id: "s-1", title: "Middle", page: 8 },
              { id: "s-2", title: "Phantom tail", page: 11 },
            ],
          },
          {
            id: "catalog-chapter-1",
            title: "Chapter two",
            startPage: 12,
            endPage: 20,
            sections: [
              { id: "s-3", title: "Second start", page: 12 },
              { id: "s-4", title: "Second middle", page: 16 },
            ],
          },
        ],
      },
    };

    const trimmed = tocWithPageCount(toc, 10);
    expect(trimmed.pages).toHaveLength(10);
    // A chapter that opens past the PDF's end cannot be read, so it leaves the
    // drawer instead of staying clickable on a page that does not exist.
    expect(trimmed.catalog?.chapters.map((chapter) => chapter.title)).toEqual([
      "Chapter one",
    ]);
    // The surviving chapter ends where the document does, and its own section
    // opening past the end leaves with it.
    expect(trimmed.catalog?.chapters[0].endPage).toBe(10);
    expect(
      trimmed.catalog?.chapters[0].sections.map((section) => section.title),
    ).toEqual(["Opening", "Middle"]);
    expect(trimmed.catalog?.pageCount).toBe(10);
    // The untouched source is not mutated; the caller keeps its own tree.
    expect(toc.catalog?.chapters).toHaveLength(2);
    expect(toc.catalog?.chapters[0].endPage).toBe(11);
  });

  it("only accepts the native source-page route for authenticated images", () => {
    expect(
      isNativeSourcePageUrl(
        "/api/knowledge-bases/math%20kb/source-page?source_path=unit%2Fsource.pdf&page=5",
      ),
    ).toBe(true);
    expect(isNativeSourcePageUrl("https://evil.example/source-page?page=5")).toBe(false);
    expect(
      isNativeSourcePageUrl("/api/knowledge-bases/math%20kb/files/source.pdf#page=5"),
    ).toBe(false);
    expect(isNativeSourcePageUrl("/api/other/source-page?page=5")).toBe(false);
  });

  it("serves all three synthetic page qualities from original text", async () => {
    const source = new SynthReaderDataSource();
    const toc = await source.getToc();
    const pages = toc.pages;
    const reflow = await source.getPage(SYNTH_BOOK, "synth-p-1");
    const imageOnly = await source.getPage(SYNTH_BOOK, "synth-p-2");
    const low = await source.getPage(SYNTH_BOOK, "synth-p-3");

    expect(pages).toHaveLength(5);
    expect(reflow.quality).toBe("ok");
    expect(reflow.blocks.some((block) => block.html.includes("北岬"))).toBe(true);
    expect(imageOnly.quality).toBe("missing");
    expect(imageOnly.blocks).toEqual([]);
    expect(imageOnly.imageUrl).toMatch(/^data:image\/svg\+xml,/);
    expect(low.quality).toBe("low");
    expect(low.imageUrl).toMatch(/^data:image\/svg\+xml,/);
  });

  it("keeps the reflow/original choice scoped to one user and book", () => {
    const store = new LocalReaderModeStore();
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("reflow");
    store.save("learner-1", SYNTH_BOOK, "original");
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("original");
    expect(store.load("learner-2", SYNTH_BOOK)).toBe("reflow");
    expect(store.load("learner-1", "another-book")).toBe("reflow");
  });

  it("keeps the scroll/paged choice scoped to one user and book", () => {
    const store = new LocalReaderLayoutStore();
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("scroll");
    store.save("learner-1", SYNTH_BOOK, "paged");
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("paged");
    expect(store.load("learner-2", SYNTH_BOOK)).toBe("scroll");
    expect(store.load("learner-1", "another-book")).toBe("scroll");
  });

  it("keeps the last read page scoped to one user and book", () => {
    const store = new LocalReaderPositionStore();
    expect(store.load("learner-1", SYNTH_BOOK)).toBeNull();
    store.save("learner-1", SYNTH_BOOK, "synth-p-4");
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("synth-p-4");
    expect(store.load("learner-2", SYNTH_BOOK)).toBeNull();
    expect(store.load("learner-1", "another-book")).toBeNull();
    store.save("learner-1", SYNTH_BOOK, "   ");
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("synth-p-4");
  });
});

describe("synth availability gate", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("ignores ?source=synth in a production build", () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("NEXT_PUBLIC_READER_SOURCE", undefined);
    expect(createReaderDataSource(new URLSearchParams("source=synth"))).toBeInstanceOf(
      ExistingApiReaderDataSource,
    );
    expect(createReaderDataSource(new URLSearchParams(""))).toBeInstanceOf(
      ExistingApiReaderDataSource,
    );
  });

  it("honours the explicit env switch even in production", () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("NEXT_PUBLIC_READER_SOURCE", "synth");
    expect(createReaderDataSource(new URLSearchParams(""))).toBeInstanceOf(
      SynthReaderDataSource,
    );
    expect(createReaderDataSource(new URLSearchParams("source=synth"))).toBeInstanceOf(
      SynthReaderDataSource,
    );
  });

  it("allows ?source=synth outside production", () => {
    vi.stubEnv("NODE_ENV", "development");
    vi.stubEnv("NEXT_PUBLIC_READER_SOURCE", undefined);
    expect(createReaderDataSource(new URLSearchParams("source=synth"))).toBeInstanceOf(
      SynthReaderDataSource,
    );
    expect(createReaderDataSource(new URLSearchParams(""))).toBeInstanceOf(
      ExistingApiReaderDataSource,
    );
    expect(createReaderDataSource(new URLSearchParams("source=api"))).toBeInstanceOf(
      ExistingApiReaderDataSource,
    );
  });

  it("addresses a Chinese-named library's book through the native source page", async () => {
    const bookId = encodeReaderBookId("我的资料", "题库/错题.pdf");
    expect(decodeReaderBookId(bookId)).toEqual({
      kbName: "我的资料",
      documentKey: "题库/错题.pdf",
    });

    const load = vi.fn(async (ref: { kbName: string; documentKey: string }) => ({
      kbName: ref.kbName,
      documentKey: ref.documentKey,
      title: "错题精讲",
      authors: ["王老师"],
      language: "zh",
      pageCount: 3,
    }));
    const source = new ExistingApiReaderDataSource(load);
    const book = await source.getBook(bookId);
    const toc = await source.getToc(bookId);
    const page = await source.getPage(bookId, "2");

    expect(book.title).toBe("错题精讲");
    expect(toc.pages.map((item) => item.id)).toEqual(["1", "2", "3"]);
    expect(page.imageUrl).toContain(
      `/api/knowledge-bases/${encodeURIComponent("我的资料")}/source-page`,
    );
    expect(page.imageUrl).toContain(
      `source_path=${encodeURIComponent("题库/错题.pdf")}`,
    );

    const route = readerPageRoute(bookId, "2");
    expect(route).toContain("/learning/reader/");
    expect(route).toContain(bookId);
    expect(route).toContain("?page=2");
  });
});

describe("reader surface", () => {
  beforeEach(() => {
    window.localStorage.clear();
    FakeIntersectionObserver.instances = [];
    resetPageGeometryCache();
  });

  afterEach(async () => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
    FakeIntersectionObserver.instances = [];
    if (originalScrollIntoView) {
      Object.defineProperty(
        Element.prototype,
        "scrollIntoView",
        originalScrollIntoView,
      );
    } else {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
    // Scroll mode fetches every page on mount; let late pages land inside act
    // before the harness unmounts the tree.
    await settleReaderPages();
  });

  it("opens in continuous scroll mode by default", async () => {
    const onPageChange = vi.fn();
    renderReader("synth-p-1", { onPageChange });

    expect(await screen.findByRole("heading", { name: "涨潮之前" })).toBeInTheDocument();
    expect(screen.getByText(/清晨五点/)).toBeInTheDocument();
    expect(screen.getByTitle("Page 1 of 5")).toBeInTheDocument();
    // The whole book is in one column; unloaded pages keep their slots.
    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(5);
    expect(screen.getByRole("button", { name: SCROLL_LABEL })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    expect(screen.getByRole("button", { name: REFLOW_LABEL })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    expect(onPageChange).not.toHaveBeenCalled();
  });

  it("opens the reader for a book in a Chinese-named knowledge base", async () => {
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    const bookId = encodeReaderBookId("我的资料", "题库/错题.pdf");
    const source = new ExistingApiReaderDataSource(async (ref) => ({
      kbName: ref.kbName,
      documentKey: ref.documentKey,
      title: "错题精讲",
      authors: ["王老师"],
      language: "zh",
      pageCount: 3,
    }));

    render(
      <ReaderScreen
        bookId={bookId}
        dataSource={source}
        initialPageId="2"
        userId="learner-1"
      />,
    );

    expect(
      await screen.findByRole("region", { name: "错题精讲" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "错题精讲" }),
    ).toBeInTheDocument();
    expect(screen.getByTitle("Page 2 of 3")).toBeInTheDocument();
  });

  it("keeps a page image's URL and slot when the viewport width changes", async () => {
    renderReader("synth-p-2");
    const image = (await screen.findByRole("img", {
      name: "Page 2 of 5",
    })) as HTMLImageElement;
    const source = image.getAttribute("src");
    const slot = pageElement("synth-p-2");
    const previousWidth = window.innerWidth;

    expect(source).not.toMatch(/[?&](w|width|dpr)=/);
    expect(image).not.toHaveAttribute("srcset");
    try {
      Object.defineProperty(window, "innerWidth", {
        configurable: true,
        value: 390,
      });
      fireEvent(window, new Event("resize"));
      expect(image.getAttribute("src")).toBe(source);
      expect(pageElement("synth-p-2")).toBe(slot);
    } finally {
      Object.defineProperty(window, "innerWidth", {
        configurable: true,
        value: previousWidth,
      });
    }
  });

  it("reserves decoded page geometry and does not remount a loaded page as a skeleton", async () => {
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    const source = new SynthReaderDataSource();
    const first = renderReader("synth-p-2", { dataSource: source });
    const image = (await screen.findByRole("img", {
      name: "Page 2 of 5",
    })) as HTMLImageElement;

    reportNaturalSize(image, 900, 1200);
    await waitFor(() =>
      expect(image.closest("button")?.style.aspectRatio).toBe("900 / 1200"),
    );
    // A page that has not loaded yet gets the same book-wide reserve, so its
    // placeholder is the height its image will actually occupy.
    await waitFor(() =>
      expect(pageElement("synth-p-3").style.aspectRatio).toBe("900 / 1200"),
    );

    first.unmount();
    renderReader("synth-p-2", { dataSource: source });
    await waitFor(() =>
      expect(pageElement("synth-p-2")).toHaveClass("tm-reader-page-slot-original"),
    );
    const remountedSlot = pageElement("synth-p-2");
    expect(remountedSlot).not.toHaveClass("tm-reader-page-placeholder");
    const remountedImage = within(remountedSlot).getByRole("img", {
      name: "Page 2 of 5",
    });
    expect(remountedImage.closest("button")?.style.aspectRatio).toBe("900 / 1200");
    expect(pageElement("synth-p-3").style.aspectRatio).toBe("900 / 1200");
  });

  it("keeps the page slot key stable when the reading mode changes", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    const slot = pageElement("synth-p-1");

    fireEvent.click(screen.getByRole("button", { name: REFLOW_LABEL }));
    expect(await screen.findByRole("img", { name: "Page 1 of 5" })).toBeInTheDocument();
    expect(pageElement("synth-p-1")).toBe(slot);

    fireEvent.click(screen.getByRole("button", { name: ORIGINAL_LABEL }));
    expect(await screen.findByText(/清晨五点/)).toBeInTheDocument();
    expect(pageElement("synth-p-1")).toBe(slot);
  });

  it("remembers the page the learner paged to", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });

    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(await screen.findByTitle("Page 2 of 5")).toBeInTheDocument();
    // Wait for the page itself, not just the counter, so the lazy loader has
    // settled before the test ends.
    expect(
      await screen.findByRole("heading", { name: "风从海上来" }),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        new LocalReaderPositionStore().load("learner-1", SYNTH_BOOK),
      ).toBe("synth-p-2"),
    );
  });

  it("only fetches pages near the viewport and updates the page from scroll position", async () => {
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    const source = new SynthReaderDataSource();
    const getPage = vi.spyOn(source, "getPage");
    const onPageChange = vi.fn();
    renderReader("synth-p-1", { dataSource: source, onPageChange });

    await screen.findByRole("heading", { name: "涨潮之前" });
    await waitForPageTracker();
    expect(getPage.mock.calls.map((call) => call[1])).toEqual(["synth-p-1"]);
    expect(pageElement("synth-p-3")).toBeInTheDocument();
    expect(screen.getByTitle("Page 1 of 5")).toBeInTheDocument();

    // The top edge is now over page 3, so its place in the book is reported
    // and the page is fetched on demand.
    intersectPage("synth-p-3");
    expect(await screen.findByRole("heading", { name: "夜航记录" })).toBeInTheDocument();
    expect(await screen.findByTitle("Page 3 of 5")).toBeInTheDocument();
    expect(onPageChange).toHaveBeenCalledWith("synth-p-3");
    expect(new Set(getPage.mock.calls.map((call) => call[1]))).toEqual(
      new Set(["synth-p-1", "synth-p-3"]),
    );
    expect(getPage.mock.calls.map((call) => call[1])).not.toContain("synth-p-2");
  });

  it("tracks the page on scroll in both directions", async () => {
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) =>
      window.setTimeout(() => callback(0), 0),
    );
    vi.stubGlobal("cancelAnimationFrame", (handle: number) => window.clearTimeout(handle));
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    await waitForPageTracker();

    intersectPage("synth-p-3");
    expect(await screen.findByTitle("Page 3 of 5")).toBeInTheDocument();

    // Scrolling up produces no new intersection, but the top edge has moved
    // back into page 2: the scroll listener must report it on its own.
    positionPagesAt("synth-p-2");
    fireEvent.scroll(scrollContainer());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.getByTitle("Page 2 of 5")).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "风从海上来" })).toBeInTheDocument();
  });

  it("switches reflow and original with one click and remembers the choice", async () => {
    const store = new LocalReaderModeStore();
    const first = renderReader("synth-p-1");

    await screen.findByRole("heading", { name: "涨潮之前" });
    fireEvent.click(screen.getByRole("button", { name: REFLOW_LABEL }));
    expect(await screen.findByRole("img", { name: "Page 1 of 5" })).toBeInTheDocument();
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("original");
    expect(screen.getByRole("button", { name: ORIGINAL_LABEL })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    fireEvent.click(screen.getByRole("button", { name: ORIGINAL_LABEL }));
    expect(await screen.findByText(/清晨五点/)).toBeInTheDocument();
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("reflow");
    expect(screen.getByRole("button", { name: REFLOW_LABEL })).toHaveAttribute(
      "aria-pressed",
      "false",
    );

    first.unmount();
    renderReader("synth-p-1", { mode: "original" });
    expect(await screen.findByRole("img", { name: "Page 1 of 5" })).toBeInTheDocument();
  });

  it("dismisses the mode hint when the click shifts the button out from under the pointer", async () => {
    renderReader("synth-p-1");
    const trigger = await screen.findByRole("button", { name: REFLOW_LABEL });
    const wrapper = trigger.parentElement!;

    fireEvent.pointerEnter(wrapper, { pointerType: "mouse" });
    await waitFor(() =>
      expect(visualTooltip()).toHaveTextContent(REFLOW_LABEL),
    );

    // A mouse press focuses the button before pointerup; the click then
    // activates it.
    fireEvent.pointerDown(trigger, { pointerType: "mouse" });
    fireEvent.focus(trigger);
    fireEvent.pointerUp(trigger, { pointerType: "mouse" });
    fireEvent.click(trigger);

    // Original mode adds the Fit action to the header row, which shifts the
    // mode button sideways while the pointer stays at its core. The browser
    // gives the leave to whatever moved under the pointer, not to this
    // trigger, so the hint cannot wait for pointerleave to hide.
    expect(await screen.findByRole("button", { name: "Fit width" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: ORIGINAL_LABEL })).toBe(trigger);
    expect(visualTooltip()).toBeNull();

    fireEvent.pointerLeave(wrapper, { pointerType: "mouse" });
    expect(visualTooltip()).toBeNull();
  });

  it("shows the mode hint for keyboard focus and hides it on Escape", async () => {
    renderReader("synth-p-1");
    const trigger = await screen.findByRole("button", { name: REFLOW_LABEL });

    fireEvent.focus(trigger);
    await waitFor(() =>
      expect(visualTooltip()).toHaveTextContent(REFLOW_LABEL),
    );

    fireEvent.keyDown(trigger.parentElement!, { key: "Escape" });
    expect(visualTooltip()).toBeNull();
  });

  it("keeps keyboard focus hints after a touch tap", async () => {
    renderReader("synth-p-1");
    const trigger = await screen.findByRole("button", { name: REFLOW_LABEL });
    const wrapper = trigger.parentElement!;

    // A touch tap shows the hint for a few seconds. It must not leave the
    // pointer-origin flag set: pointerleave is ignored for touch, so that flag
    // would otherwise suppress the next Tab focus.
    fireEvent.pointerDown(trigger, { pointerType: "touch" });
    fireEvent.pointerUp(trigger, { pointerType: "touch" });
    fireEvent.click(trigger);
    // The tap activated the mode toggle, so its label is now the original one;
    // what matters is that the touch hint is open and dismissible.
    expect(visualTooltip()).toHaveTextContent(ORIGINAL_LABEL);
    fireEvent.keyDown(wrapper, { key: "Escape" });
    expect(visualTooltip()).toBeNull();

    // The tap did not focus the button; the user tabs to it instead.
    await act(async () => undefined);
    fireEvent.focus(trigger);
    await waitFor(() =>
      expect(visualTooltip()).toHaveTextContent(ORIGINAL_LABEL),
    );
  });

  it("keeps keyboard focus hints after a press that never clicks", async () => {
    renderReader("synth-p-1");
    const trigger = await screen.findByRole("button", { name: REFLOW_LABEL });

    // A drag or a cancelled press still ends in pointerup, and the focus it
    // caused is pointer-origin focus rather than keyboard focus.
    fireEvent.pointerDown(trigger, { pointerType: "mouse" });
    fireEvent.pointerUp(trigger, { pointerType: "mouse" });
    await act(async () => undefined);

    fireEvent.focus(trigger);
    await waitFor(() =>
      expect(visualTooltip()).toHaveTextContent(REFLOW_LABEL),
    );
  });

  it("switches between scroll and paged layouts and remembers the choice", async () => {
    const store = new LocalReaderLayoutStore();
    const first = renderReader("synth-p-1");

    await screen.findByRole("heading", { name: "涨潮之前" });
    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(5);
    fireEvent.click(screen.getByRole("button", { name: SCROLL_LABEL }));

    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(1);
    expect(screen.getByRole("button", { name: PAGED_LABEL })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("paged");
    expect(screen.getByTitle("Page 1 of 5")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: PAGED_LABEL }));
    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(5);
    expect(store.load("learner-1", SYNTH_BOOK)).toBe("scroll");

    first.unmount();
    renderReader("synth-p-1", { layout: "paged" });
    expect(await screen.findByRole("heading", { name: "涨潮之前" })).toBeInTheDocument();
    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(1);
  });

  it("turns pages from the left, right, and middle tap zones in paged mode", async () => {
    const onPageChange = vi.fn();
    renderReader("synth-p-2", { layout: "paged", onPageChange });
    await screen.findByRole("heading", { name: "风从海上来" });
    // The stored layout is applied in a layout effect after the first commit.
    // Until paged mode owns the column (one slot) the tap zones are disabled,
    // so clicking earlier would be a silent no-op and the next assertion
    // would blame the page turn for the layout not being ready yet.
    await waitFor(() =>
      expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(1),
    );
    await flushReaderEffects();

    const zones = document.querySelector("[data-reader-tap-zones]") as HTMLElement;
    stubTapZoneWidth(zones, 400);

    fireEvent.click(zones, { clientX: 200 });
    expect(screen.getByTitle("Page 2 of 5")).toBeInTheDocument();
    expect(onPageChange).not.toHaveBeenCalled();

    fireEvent.click(zones, { clientX: 50 });
    expect(await screen.findByRole("heading", { name: "涨潮之前" })).toBeInTheDocument();
    expect(screen.getByTitle("Page 1 of 5")).toBeInTheDocument();
    expect(onPageChange).toHaveBeenLastCalledWith("synth-p-1");

    fireEvent.click(zones, { clientX: 350 });
    expect(await screen.findByRole("heading", { name: "风从海上来" })).toBeInTheDocument();
    expect(screen.getByTitle("Page 2 of 5")).toBeInTheDocument();
    expect(onPageChange).toHaveBeenLastCalledWith("synth-p-2");
  });

  it("leaves taps on controls and text selections alone", () => {
    const rect = { left: 0, width: 400 };
    const button = document.createElement("button");
    expect(
      PageTapZoneResolver.resolve({
        target: button,
        clientX: 10,
        rect,
        hasSelection: false,
      }),
    ).toBeNull();
    expect(
      PageTapZoneResolver.resolve({
        target: document.body,
        clientX: 10,
        rect,
        hasSelection: true,
      }),
    ).toBeNull();
    expect(
      PageTapZoneResolver.resolve({
        target: document.body,
        clientX: 200,
        rect,
        hasSelection: false,
      }),
    ).toBe("center");
    expect(
      PageTapZoneResolver.resolve({
        target: document.body,
        clientX: 10,
        rect,
        hasSelection: false,
      }),
    ).toBe("previous");
    expect(
      PageTapZoneResolver.resolve({
        target: document.body,
        clientX: 390,
        rect,
        hasSelection: false,
      }),
    ).toBe("next");
  });

  it("turns pages from the keyboard in paged mode", async () => {
    renderReader("synth-p-1", { layout: "paged" });
    await screen.findByRole("heading", { name: "涨潮之前" });
    // The layout choice is hydrated after the first render; paged mode keeps
    // one slot in the column, so wait for it before relying on the key map.
    await waitFor(() =>
      expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(1),
    );
    // The key map is a document listener attached in a passive effect; flush
    // that effect instead of assuming the column's commit ran it already.
    await flushReaderEffects();

    fireEvent.keyDown(document.body, { key: "ArrowRight" });
    expect(await screen.findByRole("heading", { name: "风从海上来" })).toBeInTheDocument();

    fireEvent.keyDown(document.body, { key: "PageDown" });
    expect(await screen.findByRole("heading", { name: "夜航记录" })).toBeInTheDocument();

    fireEvent.keyDown(document.body, { key: "ArrowLeft" });
    expect(await screen.findByRole("heading", { name: "风从海上来" })).toBeInTheDocument();

    fireEvent.keyDown(document.body, { key: "PageUp" });
    expect(await screen.findByRole("heading", { name: "涨潮之前" })).toBeInTheDocument();
  });

  it("leaves arrow keys to the browser in scroll mode", async () => {
    const onPageChange = vi.fn();
    renderReader("synth-p-1", { onPageChange });
    await screen.findByRole("heading", { name: "涨潮之前" });

    expect(fireEvent.keyDown(document.body, { key: "ArrowRight" })).toBe(true);
    expect(fireEvent.keyDown(document.body, { key: "PageDown" })).toBe(true);
    expect(screen.getByTitle("Page 1 of 5")).toBeInTheDocument();
    expect(onPageChange).not.toHaveBeenCalled();
  });

  it("falls back to the page image with a notice for missing and low pages", async () => {
    renderReader("synth-p-2");

    expect(
      await screen.findByText(
        "This page has no reflowed text yet. Showing the original page.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Page 2 of 5" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(
      await screen.findByText(
        "This page’s reflow is low quality. Showing the original page.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Page 3 of 5" })).toBeInTheDocument();
  });

  it("keeps an original page compact without visible page labels or fallback chrome", async () => {
    const message =
      "This page has no reflowed text yet. Showing the original page.";
    renderReader("synth-p-2");

    const image = await screen.findByRole("img", { name: "Page 2 of 5" });
    const page = image.closest<HTMLElement>("[data-reader-original]");
    expect(page).not.toBeNull();
    // The page title stays available to assistive technology; it is not the
    // large visible heading the original page used to repeat.
    expect(page?.querySelector("h2")).toHaveClass("sr-only");
    expect(page?.querySelector("[data-reader-page-number]")).toBeNull();
    // The only page number on screen is the header's editable "2 / 5"; its
    // accessible and hover label keeps the full "Page 2 of 5".
    const pageControl = screen.getByTitle("Page 2 of 5");
    expect(
      within(pageControl).getByRole("textbox", { name: "Page number" }),
    ).toHaveValue("2");
    expect(pageControl).toHaveTextContent("/ 5");
    expect(screen.getAllByTitle(/^Page 2( of 5)?$/)).toHaveLength(1);

    // The fallback explanation is for screen readers only: no box, no
    // exclamation mark, no tooltip, and no visible copy.
    const notice = screen.getByText(message);
    expect(notice.tagName).toBe("P");
    expect(notice).toHaveClass("sr-only");
    expect(
      screen
        .queryAllByRole("tooltip")
        .filter((tooltip) => tooltip.textContent?.includes(message)),
    ).toHaveLength(0);
    expect(document.querySelector(".tm-reader-original-warning")).toBeNull();

    // Let the remaining lazy pages settle before the test unmounts the tree.
    await screen.findByRole("heading", { name: "最后一班夜岗" });
  });

  it("zooms the original page within its limits and starts fit again on reopen", async () => {
    const first = renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });

    expect(screen.getByRole("button", { name: "Fit width" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(document.querySelector("[data-reader-zoom-value]")).toHaveTextContent(
      "100%",
    );
    expect(scrollContainer().className).toContain("overflow-x-auto");

    const zoomIn = screen.getByRole("button", { name: "Zoom in" });
    for (let step = 0; step < 12; step += 1) fireEvent.click(zoomIn);
    expect(zoomIn).toBeDisabled();
    expect(document.querySelector("[data-reader-zoom-value]")).toHaveTextContent(
      "300%",
    );
    // The zoom lives on the column, not on the page image: the overflowing
    // box has to be the column so a centred wrapper cannot strand the page
    // against one edge.
    expect(
      document.querySelector("[data-reader-column]"),
    ).toHaveAttribute("data-reader-zoom", "300");
    expect(
      document
        .querySelector("[data-reader-column]")!
        .getAttribute("style") ?? "",
    ).toContain("--reader-page-zoom: 3");
    expect(
      document.querySelector("[data-reader-image='synth-p-1:page-image']"),
    ).not.toHaveStyle({ width: "300%" });

    const zoomOut = screen.getByRole("button", { name: "Zoom out" });
    for (let step = 0; step < 12; step += 1) fireEvent.click(zoomOut);
    expect(zoomOut).toBeDisabled();
    expect(document.querySelector("[data-reader-zoom-value]")).toHaveTextContent(
      "50%",
    );

    fireEvent.click(screen.getByRole("button", { name: "Fit width" }));
    expect(document.querySelector("[data-reader-zoom-value]")).toHaveTextContent(
      "100%",
    );

    first.unmount();
    renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    expect(document.querySelector("[data-reader-zoom-value]")).toHaveTextContent(
      "100%",
    );
    expect(Object.keys(localStorage).some((key) => key.includes("zoom"))).toBe(
      false,
    );
  });

  it("shows the zoom only on the original page and the text size only on reflow", async () => {
    const reflowed = renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    expect(document.querySelector("[data-reader-page-number]")).toBeNull();
    expect(screen.getAllByTitle("Page 1 of 5")).toHaveLength(1);
    expect(screen.queryByText("Page 1")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Fit width" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Increase text size" }),
    ).toBeInTheDocument();
    reflowed.unmount();

    renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    expect(
      screen.queryByRole("button", { name: "Increase text size" }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Fit width" })).toBeInTheDocument();
  });

  it("steps reflow text size through its scale and remembers it per user", async () => {
    const first = renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "100%",
    );

    const increase = screen.getByRole("button", { name: "Increase text size" });
    fireEvent.click(increase);
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "115%",
    );
    fireEvent.click(increase);
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "130%",
    );
    expect(
      (document.querySelector(".tm-reader") as HTMLElement).style.getPropertyValue(
        "--reader-font-scale",
      ),
    ).toBe("1.3");
    expect(new LocalReaderFontSizeStore().load("learner-1")).toBe(130);

    first.unmount();
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "130%",
    );

    const larger = screen.getByRole("button", { name: "Increase text size" });
    for (let step = 0; step < 10; step += 1) fireEvent.click(larger);
    expect(larger).toBeDisabled();
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "175%",
    );

    const smaller = screen.getByRole("button", { name: "Decrease text size" });
    for (let step = 0; step < 10; step += 1) fireEvent.click(smaller);
    expect(smaller).toBeDisabled();
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "85%",
    );

    expect(new LocalReaderFontSizeStore().load("another-user")).toBe(100);
    expect(
      Object.keys(localStorage).some((key) => key.includes("content_font_scale")),
    ).toBe(false);
  });

  it("zooms the original page with ctrl+wheel and lets a plain wheel scroll", async () => {
    renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    const scroll = scrollContainer();
    const zoomValue = () => document.querySelector("[data-reader-zoom-value]");

    // One mouse wheel notch is one step, and the page zoom is cancelled.
    expect(fireEvent.wheel(scroll, { deltaY: -100, ctrlKey: true })).toBe(false);
    expect(zoomValue()).toHaveTextContent("125%");

    // A Mac pinch can report the Meta key instead of Ctrl.
    expect(fireEvent.wheel(scroll, { deltaY: 100, metaKey: true })).toBe(false);
    expect(zoomValue()).toHaveTextContent("100%");

    // Without the modifier the wheel still scrolls: no cancel, no zoom.
    expect(fireEvent.wheel(scroll, { deltaY: -100 })).toBe(true);
    expect(zoomValue()).toHaveTextContent("100%");

    // A line-mode notch (Firefox) is discrete too: one notch, one step.
    expect(
      fireEvent.wheel(scroll, { deltaY: -3, deltaMode: 1, ctrlKey: true }),
    ).toBe(false);
    expect(zoomValue()).toHaveTextContent("125%");

    // The wheel-driven step obeys the toolbar's 50–300% range.
    for (let step = 0; step < 12; step += 1) {
      fireEvent.wheel(scroll, { deltaY: -100, ctrlKey: true });
    }
    expect(zoomValue()).toHaveTextContent("300%");
    for (let step = 0; step < 12; step += 1) {
      fireEvent.wheel(scroll, { deltaY: 100, ctrlKey: true });
    }
    expect(zoomValue()).toHaveTextContent("50%");
  });

  it("accumulates small trackpad deltas into a single zoom step", async () => {
    renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    const scroll = scrollContainer();
    const zoomValue = () => document.querySelector("[data-reader-zoom-value]");

    for (const deltaY of [-20, -20]) {
      fireEvent.wheel(scroll, { deltaY, ctrlKey: true });
    }
    expect(zoomValue()).toHaveTextContent("100%");
    fireEvent.wheel(scroll, { deltaY: -20, ctrlKey: true });
    expect(zoomValue()).toHaveTextContent("125%");

    // A pinch that turns around starts over instead of paying off the
    // leftover travel from the first direction.
    fireEvent.wheel(scroll, { deltaY: -30, ctrlKey: true });
    fireEvent.wheel(scroll, { deltaY: 20, ctrlKey: true });
    fireEvent.wheel(scroll, { deltaY: 20, ctrlKey: true });
    expect(zoomValue()).toHaveTextContent("125%");
  });

  it("zooms with ctrl+wheel without turning the page", async () => {
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    const onPageChange = vi.fn();
    renderReader("synth-p-1", { mode: "original", onPageChange });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    await waitForPageTracker();
    const scroll = makeScrollable(scrollContainer());
    const zoomValue = () => document.querySelector("[data-reader-zoom-value]");
    const pageLabel = () => {
      const input = document.querySelector<HTMLInputElement>(
        "[data-reader-page-input]",
      );
      const total =
        document.querySelector("[data-reader-page-total]")?.textContent ?? "";
      return input ? `${input.value}/${total.replace("/", "").trim()}` : null;
    };

    intersectPage("synth-p-1");
    await waitFor(() => expect(pageLabel()).toBe("1/5"));

    // The gesture belongs to the reader: the browser's own zoom is cancelled.
    expect(fireEvent.wheel(scroll, { deltaY: -100, ctrlKey: true })).toBe(false);
    expect(zoomValue()).toHaveTextContent("125%");

    // Zooming reflows every slot; the page under the top edge may change, and
    // that measurement must not be reported as a page turn.
    intersectPage("synth-p-3");
    expect(pageLabel()).toBe("1/5");
    expect(onPageChange).not.toHaveBeenCalled();

    // Once the gesture settles, real scrolling reports the page again.
    afterZoomGestureSettled(() => intersectPage("synth-p-3"));
    await waitFor(() => expect(pageLabel()).toBe("3/5"));
    expect(onPageChange).toHaveBeenCalledWith("synth-p-3");
  });

  it("leaves a plain wheel in scroll mode scrolling, never zooming or paging", async () => {
    vi.stubGlobal("IntersectionObserver", FakeIntersectionObserver);
    const onPageChange = vi.fn();
    renderReader("synth-p-1", { mode: "original", onPageChange });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    await waitForPageTracker();
    const scroll = makeScrollable(scrollContainer());

    // Not cancelled: the scroll container does the scrolling, as before.
    expect(fireEvent.wheel(scroll, { deltaY: 120 })).toBe(true);
    expect(fireEvent.wheel(scroll, { deltaY: -120 })).toBe(true);
    expect(document.querySelector("[data-reader-zoom-value]")).toHaveTextContent(
      "100%",
    );
    expect(
      document.querySelector<HTMLInputElement>("[data-reader-page-input]")?.value,
    ).toBe("1");
    expect(onPageChange).not.toHaveBeenCalled();
  });

  it("widens the reading column itself for original-mode zoom", async () => {
    const { unmount } = renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    const column = () =>
      document.querySelector<HTMLElement>("[data-reader-column]");
    const scroll = makeScrollable(scrollContainer());

    // Fit keeps the plain centred column, and the page fills its slot: the
    // overflowing box must be the column, not a page spilling out of a
    // centred wrapper.
    expect(column()).not.toBeNull();
    expect(column()!.hasAttribute("data-reader-zoom")).toBe(false);
    expect(
      column()!.querySelector<HTMLElement>(".tm-reader-original-image-button")
        ?.style.width,
    ).toBe("");

    fireEvent.wheel(scroll, { deltaY: -100, ctrlKey: true });
    expect(document.querySelector("[data-reader-zoom-value]")).toHaveTextContent(
      "125%",
    );
    expect(column()).toHaveAttribute("data-reader-zoom", "125");
    expect(column()!.style.getPropertyValue("--reader-page-zoom")).toBe("1.25");

    fireEvent.wheel(scroll, { deltaY: 100, ctrlKey: true });
    expect(column()!.hasAttribute("data-reader-zoom")).toBe(false);
    unmount();

    // Paged layout shares the column, so it zooms the same way.
    renderReader("synth-p-1", { mode: "original", layout: "paged" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    fireEvent.wheel(makeScrollable(scrollContainer()), {
      deltaY: -100,
      ctrlKey: true,
    });
    expect(column()).toHaveAttribute("data-reader-zoom", "125");
  });

  it("zooms reflowed text with ctrl+wheel without resizing the page column", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    const scroll = makeScrollable(scrollContainer());

    expect(fireEvent.wheel(scroll, { deltaY: -100, ctrlKey: true })).toBe(false);
    expect(document.querySelector("[data-reader-font-size]")).toHaveTextContent(
      "115%",
    );
    // Reflow zoom is text size: the column keeps its fit width.
    expect(
      document.querySelector("[data-reader-column]")?.hasAttribute(
        "data-reader-zoom",
      ),
    ).toBe(false);
  });

  it("steps reflow text size with ctrl+wheel and remembers it", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    const scroll = scrollContainer();
    const sizeValue = () => document.querySelector("[data-reader-font-size]");

    expect(fireEvent.wheel(scroll, { deltaY: -100, ctrlKey: true })).toBe(false);
    expect(sizeValue()).toHaveTextContent("115%");
    expect(new LocalReaderFontSizeStore().load("learner-1")).toBe(115);

    // A partial trackpad delta alone does not step.
    fireEvent.wheel(scroll, { deltaY: -20, ctrlKey: true });
    expect(sizeValue()).toHaveTextContent("115%");

    // Ctrl+0 with focus in the reader returns to 100% and persists it.
    scroll.focus();
    expect(fireEvent.keyDown(scroll, { key: "0", ctrlKey: true })).toBe(false);
    expect(sizeValue()).toHaveTextContent("100%");
    expect(new LocalReaderFontSizeStore().load("learner-1")).toBe(100);
  });

  it("applies Ctrl+=, Ctrl+- and Ctrl+0 only while the reader has focus", async () => {
    renderReader("synth-p-1", { mode: "original" });
    await screen.findByRole("img", { name: "Page 1 of 5" });
    const scroll = scrollContainer();
    const zoomValue = () => document.querySelector("[data-reader-zoom-value]");

    // Focus is outside the reader: the browser's page zoom stays untouched.
    expect(fireEvent.keyDown(document.body, { key: "=", ctrlKey: true })).toBe(
      true,
    );
    expect(zoomValue()).toHaveTextContent("100%");

    scroll.focus();
    expect(fireEvent.keyDown(scroll, { key: "=", ctrlKey: true })).toBe(false);
    expect(zoomValue()).toHaveTextContent("125%");
    fireEvent.keyDown(scroll, { key: "+", ctrlKey: true });
    expect(zoomValue()).toHaveTextContent("150%");
    expect(fireEvent.keyDown(scroll, { key: "-", ctrlKey: true })).toBe(false);
    expect(zoomValue()).toHaveTextContent("125%");

    fireEvent.keyDown(scroll, { key: "0", ctrlKey: true });
    expect(zoomValue()).toHaveTextContent("100%");
  });

  it("pans a zoomed reader with the middle button", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    await flushReaderEffects();
    const scroll = makeScrollable(scrollContainer());
    await waitForMiddleButtonPan(scroll);
    scroll.scrollLeft = 300;
    scroll.scrollTop = 900;

    // Middle press on a scrollable column: cancelled, so the browser neither
    // starts autoscroll nor pastes the primary selection (Linux).
    expect(
      fireEvent.pointerDown(scroll, {
        button: 1,
        pointerType: "mouse",
        pointerId: 11,
        clientX: 400,
        clientY: 300,
      }),
    ).toBe(false);
    expect(document.body.style.cursor).toBe("grabbing");
    expect(document.body.style.userSelect).toBe("none");
    // The app sets `scroll-behavior: smooth` on <html>; a pan must not animate.
    expect(scroll.style.scrollBehavior).toBe("auto");

    // The content follows the pointer exactly: 50px right and 40px down.
    fireEvent.pointerMove(scroll, { pointerId: 11, clientX: 350, clientY: 340 });
    expect(scroll.scrollLeft).toBe(350);
    expect(scroll.scrollTop).toBe(860);
    fireEvent.pointerMove(scroll, { pointerId: 11, clientX: 250, clientY: 260 });
    expect(scroll.scrollLeft).toBe(450);
    expect(scroll.scrollTop).toBe(940);

    // A different pointer's moves are not this drag.
    fireEvent.pointerMove(scroll, { pointerId: 12, clientX: 0, clientY: 0 });
    expect(scroll.scrollLeft).toBe(450);

    fireEvent.pointerUp(scroll, { pointerId: 11, clientX: 250, clientY: 260 });
    expect(document.body.style.cursor).toBe("");
    expect(document.body.style.userSelect).toBe("");
    expect(scroll.style.scrollBehavior).toBe("");

    // The same press ends cleanly on cancel, restoring the styles.
    fireEvent.pointerDown(scroll, {
      button: 1,
      pointerType: "mouse",
      pointerId: 13,
      clientX: 400,
      clientY: 300,
    });
    expect(document.body.style.cursor).toBe("grabbing");
    fireEvent.pointerCancel(scroll, { pointerId: 13 });
    expect(document.body.style.cursor).toBe("");
    expect(document.body.style.userSelect).toBe("");

    // Losing the capture (the browser took the pointer away) ends it too.
    fireEvent.pointerDown(scroll, {
      button: 1,
      pointerType: "mouse",
      pointerId: 14,
      clientX: 400,
      clientY: 300,
    });
    scroll.dispatchEvent(
      new PointerEvent("lostpointercapture", { pointerId: 14 }),
    );
    fireEvent.pointerMove(scroll, { pointerId: 14, clientX: 200, clientY: 100 });
    expect(scroll.scrollLeft).toBe(450);
    expect(scroll.scrollTop).toBe(940);
    expect(document.body.style.cursor).toBe("");
    expect(document.body.style.userSelect).toBe("");
  });

  it("still cancels the middle click's own defaults inside the reader", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    await flushReaderEffects();
    const scroll = makeScrollable(scrollContainer());
    await waitForMiddleButtonPan(scroll);

    // mousedown starts autoscroll in Chromium; auxclick is the Linux paste
    // and the link/new-tab open. Both are cancelled only inside the reader.
    expect(fireEvent.mouseDown(scroll, { button: 1 })).toBe(false);
    expect(fireAuxClick(scroll)).toBe(false);
    expect(fireAuxClick(document.body)).toBe(true);
  });

  it("leaves left, pen and touch presses to their own behaviour", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    await flushReaderEffects();
    const scroll = makeScrollable(scrollContainer());
    scroll.scrollLeft = 300;
    scroll.scrollTop = 900;

    expect(
      fireEvent.pointerDown(scroll, {
        button: 0,
        pointerType: "mouse",
        pointerId: 21,
        clientX: 400,
        clientY: 300,
      }),
    ).toBe(true);
    fireEvent.pointerMove(scroll, { pointerId: 21, clientX: 300, clientY: 200 });
    expect(scroll.scrollLeft).toBe(300);
    expect(scroll.scrollTop).toBe(900);
    expect(document.body.style.cursor).toBe("");

    // Pen and touch never pan, even when they report the middle button.
    for (const pointerType of ["pen", "touch"]) {
      expect(
        fireEvent.pointerDown(scroll, {
          button: 1,
          pointerType,
          pointerId: 22,
          clientX: 400,
          clientY: 300,
        }),
      ).toBe(true);
      expect(document.body.style.cursor).toBe("");
    }
  });

  it("does not intercept the middle button when the content fits", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    await flushReaderEffects();
    const scroll = scrollContainer();
    scroll.scrollTop = 40;

    expect(
      fireEvent.pointerDown(scroll, {
        button: 1,
        pointerType: "mouse",
        pointerId: 31,
        clientX: 400,
        clientY: 300,
      }),
    ).toBe(true);
    expect(fireEvent.mouseDown(scroll, { button: 1 })).toBe(true);
    expect(fireAuxClick(scroll)).toBe(true);
    fireEvent.pointerMove(scroll, { pointerId: 31, clientX: 200, clientY: 100 });
    expect(scroll.scrollTop).toBe(40);
    expect(document.body.style.cursor).toBe("");
    expect(document.body.style.userSelect).toBe("");
  });

  it("steps the lightbox zoom with ctrl+wheel", async () => {
    renderReader("g-p-1", {
      layout: "paged",
      dataSource: new GalleryReaderDataSource(),
      userId: "lightbox-user",
    });
    fireEvent.click(await screen.findByRole("button", { name: "Figure A" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("100%")).toBeInTheDocument();

    expect(fireEvent.wheel(dialog, { deltaY: -100, ctrlKey: true })).toBe(false);
    expect(within(dialog).getByText("125%")).toBeInTheDocument();

    for (let step = 0; step < 20; step += 1) {
      fireEvent.wheel(dialog, { deltaY: -100, ctrlKey: true });
    }
    expect(within(dialog).getByText("600%")).toBeInTheDocument();

    fireEvent.keyDown(dialog, { key: "0", ctrlKey: true });
    expect(within(dialog).getByText("100%")).toBeInTheDocument();
  });

  it("pans a zoomed lightbox image with the middle button", async () => {
    renderReader("g-p-1", {
      layout: "paged",
      dataSource: new GalleryReaderDataSource(),
      userId: "lightbox-user",
    });
    fireEvent.click(await screen.findByRole("button", { name: "Figure A" }));
    const dialog = await screen.findByRole("dialog");
    const image = within(dialog).getByRole("img");
    const transform = () => (image as HTMLImageElement).style.transform;

    // At fit the image cannot pan, so the middle press is left alone.
    expect(
      fireEvent.pointerDown(image, {
        button: 1,
        pointerType: "mouse",
        pointerId: 41,
        clientX: 200,
        clientY: 200,
      }),
    ).toBe(true);
    fireEvent.pointerUp(image, { pointerId: 41 });
    expect(transform()).toBe("translate(0px, 0px) scale(1)");

    fireEvent.click(within(dialog).getByRole("button", { name: "Zoom in" }));
    expect(
      fireEvent.pointerDown(image, {
        button: 1,
        pointerType: "mouse",
        pointerId: 42,
        clientX: 200,
        clientY: 200,
      }),
    ).toBe(false);
    expect(image).toHaveClass("cursor-grabbing");

    fireEvent.pointerMove(image, { pointerId: 42, clientX: 170, clientY: 180 });
    expect(transform()).toBe("translate(-30px, -20px) scale(1.25)");

    fireEvent.pointerUp(image, { pointerId: 42, clientX: 170, clientY: 180 });
    expect(image).toHaveClass("cursor-grab");
    // A middle drag never turns the page, however far it travels.
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "Figure A");
  });

  it("navigates every loaded image in the lightbox and returns focus on close", async () => {
    renderReader("g-p-1", {
      layout: "paged",
      dataSource: new GalleryReaderDataSource(),
      userId: "lightbox-user",
    });
    await screen.findByRole("button", { name: "Figure A" });

    // Load the other two pages so the gallery covers the whole book.
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    await screen.findByRole("button", { name: /Page 2 of 3/ });
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    await screen.findByRole("button", { name: "Figure B" });
    fireEvent.click(screen.getByRole("button", { name: "Previous page" }));
    fireEvent.click(screen.getByRole("button", { name: "Previous page" }));
    const figure = await screen.findByRole("button", { name: "Figure A" });
    // Reflowed figures get role=button on the image itself, so the trigger is
    // the same element unless the markup wraps it in a real control.
    const trigger =
      figure.tagName === "IMG"
        ? (figure as HTMLImageElement)
        : figure.querySelector("img");
    if (!(trigger instanceof HTMLImageElement)) {
      throw new Error("Figure A is not an image");
    }
    await waitFor(() => expect(trigger).toHaveAttribute("tabindex", "0"));

    fireEvent.click(figure);
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(
      within(dialog).getByRole("button", { name: "Previous image" }),
    ).toBeDisabled();
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "Figure A");
    await waitFor(() =>
      expect(dialog.contains(document.activeElement)).toBe(true),
    );

    fireEvent.click(within(dialog).getByRole("button", { name: "Zoom in" }));
    expect(within(dialog).getByText("125%")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Zoom out" }));
    expect(within(dialog).getByText("100%")).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole("button", { name: "Next image" }));
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "扫描页");

    fireEvent.keyDown(dialog, { key: "ArrowRight" });
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "Figure B");
    expect(
      within(dialog).getByRole("button", { name: "Next image" }),
    ).toBeDisabled();

    fireEvent.keyDown(dialog, { key: "ArrowLeft" });
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "扫描页");

    // A left swipe at fit size is the phone's next-page gesture.
    const slide = within(dialog).getByRole("img");
    fireEvent.pointerDown(slide, {
      pointerId: 7,
      button: 0,
      clientX: 320,
      clientY: 240,
    });
    fireEvent.pointerUp(slide, { pointerId: 7, clientX: 220, clientY: 240 });
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "Figure B");

    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    expect(document.activeElement).toHaveAttribute("alt", "Figure A");
    expect(document.activeElement).toHaveAttribute(
      "data-reader-image",
      "g-p-1:image:0",
    );
    expect(screen.getByTitle("Page 1 of 3")).toBeInTheDocument();
  });

  it("opens a fallback page image in the lightbox as one picture", async () => {
    renderReader("g-p-2", {
      layout: "paged",
      dataSource: new GalleryReaderDataSource(),
      userId: "lightbox-user",
    });
    const pageImage = await screen.findByRole("button", {
      name: /Page 2 of 3/,
    });
    fireEvent.click(pageImage);

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "扫描页");
    expect(
      within(dialog).queryByRole("button", { name: "Previous image" }),
    ).toBeNull();
    expect(
      within(dialog).queryByRole("button", { name: "Next image" }),
    ).toBeNull();
  });

  it("uses the same compact page when the reflowed view falls back or original is chosen", async () => {
    const first = renderReader("synth-p-2");
    await screen.findByRole("img", { name: "Page 2 of 5" });
    expect(document.querySelector("[data-reader-original]")).not.toBeNull();
    await screen.findByRole("heading", { name: "最后一班夜岗" });
    first.unmount();

    renderReader("synth-p-1", { mode: "original" });
    const image = await screen.findByRole("img", { name: "Page 1 of 5" });
    expect(document.querySelector("[data-reader-original]")).not.toBeNull();
    expect(
      screen.queryByRole("img", {
        name: "This page has no reflowed text yet. Showing the original page.",
      }),
    ).not.toBeInTheDocument();
    expect(image.closest("[data-reader-original]")).not.toBeNull();
    await screen.findByRole("img", { name: "Page 5 of 5" });
  });

  it("opens a book + page deep link directly", async () => {
    const scrollTo = vi.fn();
    const intoViewSpy = vi.fn();
    const originalScrollTo = Object.getOwnPropertyDescriptor(
      Element.prototype,
      "scrollTo",
    );
    const originalScrollIntoView = Object.getOwnPropertyDescriptor(
      Element.prototype,
      "scrollIntoView",
    );
    Object.defineProperty(Element.prototype, "scrollTo", {
      configurable: true,
      writable: true,
      value: scrollTo,
    });
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      configurable: true,
      writable: true,
      value: intoViewSpy,
    });
    try {
      renderReader("synth-p-3");

      expect(
        await screen.findByRole("heading", { name: "夜航记录" }),
      ).toBeInTheDocument();
      expect(screen.getByTitle("Page 3 of 5")).toBeInTheDocument();
      await waitFor(() =>
        expect(scrollTo).toHaveBeenCalledWith({ top: expect.any(Number) }),
      );
      expect(scrollTo.mock.contexts).toContain(scrollContainer());
      expect(intoViewSpy).not.toHaveBeenCalled();
      expect(
        screen.getByText(
          "This page’s reflow is low quality. Showing the original page.",
        ),
      ).toBeInTheDocument();
    } finally {
      if (originalScrollTo) {
        Object.defineProperty(Element.prototype, "scrollTo", originalScrollTo);
      } else {
        delete (Element.prototype as { scrollTo?: unknown }).scrollTo;
      }
      if (originalScrollIntoView) {
        Object.defineProperty(
          Element.prototype,
          "scrollIntoView",
          originalScrollIntoView,
        );
      } else {
        delete (Element.prototype as { scrollIntoView?: unknown })
          .scrollIntoView;
      }
    }
  });

  /**
   * Turns the page in the very commit that delivers the book, before the
   * reader's passive effects run. That is the tick in which a page turn used
   * to be undone by the page the reader opened at: the mutation observer
   * callback is a microtask, so it lands after the insert and before React
   * flushes its passive effects.
   *
   * The header's Next page control is the page turn: the contents drawer is
   * closed by default and holds the catalog, not a page list, so it cannot be
   * used from inside this commit.
   */
  function TurnOnContentsArrival({ label }: { label: string }) {
    const clicked = useRef(false);
    useLayoutEffect(() => {
      const turn = () => {
        if (clicked.current) return;
        // Wait for the commit that paints the page column, not the loading
        // state that precedes it.
        if (!document.querySelector("[data-reader-page-id]")) return;
        const next = Array.from(
          document.querySelectorAll<HTMLButtonElement>("button"),
        ).find((button) => button.getAttribute("aria-label") === label);
        if (!next) return;
        clicked.current = true;
        next.click();
      };
      const observer = new MutationObserver(turn);
      observer.observe(document.body, { childList: true, subtree: true });
      turn();
      return () => observer.disconnect();
    }, [label]);
    return null;
  }

  it("keeps a page turn made as the contents arrive", async () => {
    render(
      <>
        <ReaderScreen
          bookId={SYNTH_BOOK}
          dataSource={new SynthReaderDataSource()}
          initialPageId="synth-p-1"
          userId="learner-1"
        />
        <TurnOnContentsArrival label="Next page" />
      </>,
    );

    // The contents landed naming page one, and the learner turned the page in
    // that same tick. The stale route must not pull the reader back.
    await waitFor(() =>
      expect(screen.getByTitle("Page 2 of 5")).toBeInTheDocument(),
    );
    expect(await screen.findByRole("heading", { name: "夜航记录" })).toBeInTheDocument();
  });

  it("jumps to a page chosen in the table of contents", async () => {
    // The drawer is the only contents surface now, and it starts closed. A
    // section click is a reading navigation like any other: the page column
    // moves to that page and the drawer marks its chapter as current.
    class CatalogReaderDataSource extends SynthReaderDataSource {
      async getTocCatalog() {
        return {
          chapters: [
            {
              id: "synth-ch-2",
              title: "第二章　盐雾中的记录",
              startPage: 3,
              endPage: 4,
              sections: [
                { id: "synth-s-3", title: "夜航记录", page: 3 },
                { id: "synth-s-4", title: "铜锈与旧刻度", page: 4 },
              ],
            },
          ],
          truncated: false,
          pageCount: 5,
        };
      }
    }

    renderReader("synth-p-1", {
      dataSource: new CatalogReaderDataSource(),
      // Another test in this file stores the original-image view for this
      // learner and book; pin the reflowed body so the passage is text.
      mode: "reflow",
    });
    await screen.findByRole("heading", { name: "涨潮之前" });

    fireEvent.click(screen.getByRole("button", { name: "Table of contents" }));
    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    // Only the chapter holding the reading position opens on its own; a
    // chapter the learner wants to jump elsewhere in unfolds on request.
    fireEvent.click(
      await within(nav).findByRole("button", {
        name: "Show sections for 第二章　盐雾中的记录",
      }),
    );
    fireEvent.click(
      await within(nav).findByRole("button", { name: "铜锈与旧刻度" }),
    );

    await waitFor(() =>
      expect(screen.getByTitle("Page 4 of 5")).toBeInTheDocument(),
    );
    expect(
      within(nav).getByRole("button", { name: "第二章　盐雾中的记录" }),
    ).toHaveAttribute("aria-current", "location");
    expect(
      within(nav).getByRole("button", { name: "铜锈与旧刻度" }),
    ).toHaveAttribute("aria-current", "page");
  });

  it("builds a direct reader route and exposes the citation action", async () => {
    expect(readerPageRoute("book/1", "page 2", { source: "synth" })).toBe(
      "/learning/reader/book%2F1?page=page+2&source=synth",
    );
    render(
      <ContextReferenceTree
        direction="down"
        summaryNoun="references"
        items={[
          {
            key: "book-1",
            icon: BookOpen,
            kind: "Book",
            label: "1 chapters",
            action: { label: "Open in reader", href: "/learning/reader/book-1?page=p1" },
          },
        ]}
      />,
    );
    expect(screen.getByRole("link", { name: "Open in reader" })).toHaveAttribute(
      "href",
      "/learning/reader/book-1?page=p1",
    );
  });

  it("does not link a DeepTutor catalogue book id into the reader", () => {
    // A stored book reference carries the catalogue's own id and page ids
    // (`bk_…`), which the reader route cannot decode. Offering a link anyway
    // landed the learner on the reader's load-failure state.
    render(
      <ChatMessageList
        messages={[
          {
            id: 1,
            role: "user",
            content: "Summarise this chapter",
            parentMessageId: null,
            requestSnapshot: {
              content: "Summarise this chapter",
              enabledTools: [],
              knowledgeBases: [],
              language: "en",
              bookReferences: [
                { book_id: "bk_7c1f2a9d", page_ids: ["bk_7c1f2a9d:p12"] },
              ],
            },
          },
        ]}
        isStreaming={false}
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );
    expect(screen.getByText("Book")).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: "Open in reader" }),
    ).not.toBeInTheDocument();
  });

  it("links a stored reader id to its page", () => {
    const bookId = encodeReaderBookId("我的资料", "题库/错题.pdf");
    render(
      <ChatMessageList
        messages={[
          {
            id: 1,
            role: "user",
            content: "Summarise this chapter",
            parentMessageId: null,
            requestSnapshot: {
              content: "Summarise this chapter",
              enabledTools: [],
              knowledgeBases: [],
              language: "en",
              bookReferences: [{ book_id: bookId, page_ids: ["2"] }],
            },
          },
        ]}
        isStreaming={false}
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />,
    );
    expect(screen.getByRole("link", { name: "Open in reader" })).toHaveAttribute(
      "href",
      readerPageRoute(bookId, "2"),
    );
  });
});

describe("page URL sync", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("writes the first page at once and coalesces the rest", () => {
    vi.useFakeTimers();
    const write = vi.fn();
    const sync = createThrottledCallback<string>(write, 250);

    sync.push("page-1");
    expect(write).toHaveBeenCalledTimes(1);
    expect(write).toHaveBeenCalledWith("page-1");

    sync.push("page-2");
    sync.push("page-3");
    expect(write).toHaveBeenCalledTimes(1);

    vi.advanceTimersByTime(250);
    expect(write).toHaveBeenCalledTimes(2);
    expect(write).toHaveBeenLastCalledWith("page-3");
    sync.cancel();
  });
});
