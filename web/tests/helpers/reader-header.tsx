// MIT-licensed project file (not derived from DeepTutor sources).

import { fireEvent, render } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";

import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { initI18n } from "@/i18n/init";
import {
  LocalReaderLayoutStore,
  SynthReaderDataSource,
  type ReaderDataSource,
  type ReaderFontSizeStore,
  type ReaderLayoutMode,
  type ReaderModeStore,
} from "@/lib/reader";
import { settleReaderPages } from "@/tests/helpers/reader";

export const BOOK = "synth-lighthouse-notes";

initI18n("en");

export type ResizeCallback = (
  entries: ResizeObserverEntry[],
  observer: ResizeObserver,
) => void;

export class FakeResizeObserver {
  static instances: FakeResizeObserver[] = [];

  private readonly callback: ResizeCallback;

  constructor(callback: ResizeCallback) {
    this.callback = callback;
    FakeResizeObserver.instances.push(this);
  }

  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}

  resize(width: number): void {
    this.callback(
      [{ contentRect: { width } } as ResizeObserverEntry],
      this as unknown as ResizeObserver,
    );
  }
}

export function renderReader(
  initialPageId = "synth-p-1",
  options: {
    layout?: ReaderLayoutMode;
    citedPageId?: string;
    compact?: boolean;
    dataSource?: ReaderDataSource;
    fontSizeStore?: ReaderFontSizeStore;
    modeStore?: ReaderModeStore;
    onOpenInLibrary?: (pageId: string) => void;
    onViewInLibrary?: () => void;
  } = {},
) {
  const userId = "learner-header";
  if (options.layout) {
    new LocalReaderLayoutStore().save(userId, BOOK, options.layout);
  }
  return render(
    <ReaderScreen
      bookId={BOOK}
      dataSource={options.dataSource ?? new SynthReaderDataSource()}
      initialPageId={initialPageId}
      citedPageId={options.citedPageId}
      compact={options.compact}
      fontSizeStore={options.fontSizeStore}
      modeStore={options.modeStore}
      userId={userId}
      onOpenInLibrary={options.onOpenInLibrary}
      onViewInLibrary={options.onViewInLibrary}
    />,
  );
}

export function header(): HTMLElement {
  const element = document.querySelector<HTMLElement>("[data-reader-header]");
  if (!element) throw new Error("Reader header is not rendered");
  return element;
}

export function headerZone(name: "left" | "center" | "right"): HTMLElement {
  const element = header().querySelector<HTMLElement>(
    `[data-reader-zone="${name}"]`,
  );
  if (!element) throw new Error(`Reader header ${name} zone is not rendered`);
  return element;
}

/**
 * The header's one-row geometry in jsdom, using the widths its CSS declares.
 *
 * jsdom has no layout engine, so the zones are measured from the rendered
 * control counts and the header's own fit mode. This mirrors the CSS: equal
 * side columns while `data-reader-fit="roomy"`, and a flexible title beside
 * fixed centre/right groups while `"tight"`.
 */
export function headerBoxes(width: number) {
  const element = header();
  const compact = element.dataset.compact === "true";
  const mobile = element.dataset.layout === "mobile";
  const roomy = element.dataset.readerFit === "roomy";
  const button = mobile ? 36 : compact ? 24 : 32;
  const padding = mobile ? 6 : compact ? 4 : 8;
  const zoneGap = mobile ? 4 : compact ? 2 : 8;
  const controlGap = compact ? 0 : 2;
  const groupGap = compact ? 2 : 4;
  const zoomValue = compact ? 26 : 40;
  const leftButtons = element.querySelectorAll(
    '[data-reader-zone="left"] > button',
  ).length;
  const rightButtons = element.querySelectorAll(
    '[data-reader-zone="right"] button',
  ).length;
  const centerActions = element.querySelectorAll(
    '[data-reader-zone="center"] [data-reader-action]',
  ).length;
  const zoom = element.querySelector("[data-reader-zoom-group]");
  const pagerWidth = button * 2 + 40 + 20 + groupGap * 3;
  const zoomWidth = zoom ? button * 2 + zoomValue + 2 * 2 : 0;
  const centerWidth =
    pagerWidth +
    (zoom ? groupGap + zoomWidth : 0) +
    centerActions * (button + controlGap);
  const rightWidth =
    rightButtons * button + Math.max(0, rightButtons - 1) * controlGap;
  const leftFixed =
    leftButtons * button + Math.max(0, leftButtons - 1) * controlGap;
  const content = width - padding * 2;
  const leftWidth = roomy
    ? (content - centerWidth - zoneGap * 2) / 2
    : content - centerWidth - rightWidth - zoneGap * 2;
  const titleLeft = padding + leftFixed + (leftButtons ? controlGap : 0);
  const titleRight = padding + leftWidth;
  const centerLeft = titleRight + zoneGap;
  const centerRight = centerLeft + centerWidth;
  const rightLeft = centerRight + zoneGap;
  return {
    title: { left: titleLeft, right: titleRight, width: titleRight - titleLeft },
    center: { left: centerLeft, right: centerRight, width: centerWidth },
    right: { left: rightLeft, right: rightLeft + rightWidth, width: rightWidth },
  };
}

export function scrollContainer(): HTMLElement {
  const element = document.querySelector<HTMLElement>("[data-reader-scroll]");
  if (!element) throw new Error("Reader scroll container is not rendered");
  return element;
}

export function scrollTo(element: HTMLElement, top: number): void {
  element.scrollTop = top;
  fireEvent.scroll(element);
}

export function stubTapWidth(element: HTMLElement, width = 400): void {
  Object.defineProperty(element, "getBoundingClientRect", {
    configurable: true,
    value: () => ({
      x: 0,
      y: 0,
      top: 0,
      left: 0,
      right: width,
      bottom: 900,
      width,
      height: 900,
      toJSON: () => ({}),
    }),
  });
}

export function setupReaderHeader(): void {
  FakeResizeObserver.instances = [];
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
}

export async function cleanupReaderHeader(): Promise<void> {
  await settleReaderPages();
  vi.unstubAllGlobals();
}

beforeEach(setupReaderHeader);
afterEach(cleanupReaderHeader);
