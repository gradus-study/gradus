// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, waitFor } from "@testing-library/react";
import { useLayoutEffect, useRef } from "react";
import { afterEach, beforeEach, expect, vi } from "vitest";

import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { initI18n } from "@/i18n/init";
import {
  LocalReaderLayoutStore,
  LocalReaderModeStore,
  resetPageGeometryCache,
  SynthReaderDataSource,
  type ReaderDataSource,
  type ReaderLayoutMode,
  type ReaderPage,
  type ReaderToc,
  type ReaderViewMode,
} from "@/lib/reader";
import { settleReaderPages } from "./reader";

initI18n("en");

// Spies here sit on DOM prototypes (canvas, geometry, scrolling). A leaked
// one changes what the next test — or the next file in this worker — measures.
afterEach(() => {
  vi.restoreAllMocks();
});

export const SYNTH_BOOK = "synth-lighthouse-notes";
export const REFLOW_LABEL =
  "Current: reflowed. Click to switch to the original.";
export const ORIGINAL_LABEL = "Current: original. Click to switch to reflowed.";
export const SCROLL_LABEL =
  "Current: scrolling. Click to switch to one page at a time.";
export const PAGED_LABEL =
  "Current: one page at a time. Click to switch to scrolling.";

/** The shared Tooltip renders its visible hint through a body portal. */
export function visualTooltip(): HTMLElement | null {
  return document.body.querySelector('[role="tooltip"].fixed');
}

// jsdom does not implement `scrollIntoView`; tests that need it install their
// own and this restores whatever was there before.
const originalScrollIntoView = Object.getOwnPropertyDescriptor(
  Element.prototype,
  "scrollIntoView",
);

export interface RenderReaderOptions {
  onPageChange?: (pageId: string) => void;
  layout?: ReaderLayoutMode;
  mode?: ReaderViewMode;
  userId?: string;
  dataSource?: ReaderDataSource;
}

export function renderReader(
  initialPageId: string,
  options: RenderReaderOptions = {},
) {
  const userId = options.userId ?? "learner-1";
  if (options.layout) {
    new LocalReaderLayoutStore().save(userId, SYNTH_BOOK, options.layout);
  }
  if (options.mode) {
    new LocalReaderModeStore().save(userId, SYNTH_BOOK, options.mode);
  }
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

type FakeObserverCallback = (
  entries: IntersectionObserverEntry[],
  observer: IntersectionObserver,
) => void;

/**
 * jsdom has no layout, so nothing can "scroll". This observer lets a test name
 * the page that now sits under the viewport's top edge; the reader's scroll
 * tracker and near-viewport loader both receive the same intersection.
 */
export class FakeIntersectionObserver {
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
      [
        {
          target,
          isIntersecting: true,
          intersectionRatio: 1,
        } as IntersectionObserverEntry,
      ],
      this as unknown as IntersectionObserver,
    );
  }
}

export function pageElement(pageId: string): HTMLElement {
  const element = document.querySelector<HTMLElement>(
    `[data-reader-page-id="${pageId}"]`,
  );
  if (!element) throw new Error(`Page slot ${pageId} is not rendered`);
  return element;
}

/** Give the page slots real geometry so the tracker can measure the top edge. */
export function positionPagesAt(pageId: string): void {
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
export function intersectPage(pageId: string): void {
  const element = pageElement(pageId);
  fireEvent.wheel(scrollContainer());
  positionPagesAt(pageId);
  act(() => {
    for (const observer of FakeIntersectionObserver.instances)
      observer.emit(element);
  });
}

export function scrollContainer(): HTMLElement {
  const element = document.querySelector<HTMLElement>("[data-reader-scroll]");
  if (!element) throw new Error("Scroll container is not rendered");
  return element;
}

// jsdom has no layout: every element reports a 0x0 viewport and no overflow,
// so the pan hook would rightly treat the reader as unscrollable. Give the
// column a page larger than its viewport; scrollLeft/scrollTop stay writable,
// which is exactly how the hook moves the view.
export function makeScrollable(element: HTMLElement): HTMLElement {
  const metrics = {
    scrollWidth: 1600,
    scrollHeight: 4800,
    clientWidth: 800,
    clientHeight: 600,
  };
  for (const [name, value] of Object.entries(metrics)) {
    Object.defineProperty(element, name, {
      configurable: true,
      get: () => value,
    });
  }
  return element;
}

/** `fireEvent.auxClick` does not exist in this Testing Library build. */
export function fireAuxClick(element: Element, button = 1): boolean {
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
export async function waitForMiddleButtonPan(
  element: HTMLElement,
): Promise<void> {
  await waitFor(() => {
    expect(fireAuxClick(element)).toBe(false);
  });
}

/**
 * The tracker attaches in a passive effect after the page column renders; a
 * heading appearing does not guarantee that effect has run yet.
 */
export async function waitForPageTracker(): Promise<void> {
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
export async function flushReaderEffects(): Promise<void> {
  await act(async () => {});
}

/**
 * The scroll tracker ignores measurements for ZOOM_GESTURE_SETTLE_MS after a
 * zoom gesture, comparing the current clock with the time of the gesture.
 * Move the clock past that boundary for one synchronous report instead of
 * sleeping through it: the condition is component state, not elapsed time.
 */
export function afterZoomGestureSettled<T>(run: () => T): T {
  const realNow = Date.now;
  const clock = vi.spyOn(Date, "now").mockReturnValue(realNow() + 1000);
  try {
    return run();
  } finally {
    clock.mockRestore();
  }
}

export function stubTapZoneWidth(element: HTMLElement, width: number): void {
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

export class GalleryFixture {
  static svg(label: string): string {
    return `data:image/svg+xml,${encodeURIComponent(
      `<svg xmlns="http://www.w3.org/2000/svg" width="400" height="600"><text x="20" y="40">${label}</text></svg>`,
    )}`;
  }
}

/** jsdom never decodes images; give the load handler the size a browser would. */
export function reportNaturalSize(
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
export class GalleryReaderDataSource implements ReaderDataSource {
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

export function TurnOnContentsArrival({ label }: { label: string }) {
  const clicked = useRef(false);
  useLayoutEffect(() => {
    const turn = () => {
      if (clicked.current) return;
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

export function setupReaderSurfaceHooks(): void {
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
}
