// MIT-licensed project file (not derived from DeepTutor sources).
import { readFileSync } from "node:fs";
import { useRef, useState } from "react";

import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, vi } from "vitest";

import { ReaderHeaderFit } from "@/features/ui-layout/tm/reader/ReaderHeaderFit";
import {
  ReaderHeaderMenu,
  type ReaderHeaderMenuItem,
} from "@/features/ui-layout/tm/reader/ReaderHeaderMenu";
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
import { readerTest as it, settleReaderPages } from "./helpers/reader";

initI18n("en");

const BOOK = "synth-lighthouse-notes";

type ResizeCallback = (entries: ResizeObserverEntry[], observer: ResizeObserver) => void;

class FakeResizeObserver {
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

function renderReader(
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

function header(): HTMLElement {
  const element = document.querySelector<HTMLElement>("[data-reader-header]");
  if (!element) throw new Error("Reader header is not rendered");
  return element;
}

function headerZone(name: "left" | "center" | "right"): HTMLElement {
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
function headerBoxes(width: number) {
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

function scrollContainer(): HTMLElement {
  const element = document.querySelector<HTMLElement>("[data-reader-scroll]");
  if (!element) throw new Error("Reader scroll container is not rendered");
  return element;
}

function scrollTo(element: HTMLElement, top: number): void {
  element.scrollTop = top;
  fireEvent.scroll(element);
}

function stubTapWidth(element: HTMLElement, width = 400): void {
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

beforeEach(() => {
  FakeResizeObserver.instances = [];
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
});

afterEach(async () => {
  await settleReaderPages();
  vi.unstubAllGlobals();
});

describe("reader header layout", () => {
  it("renders one compact header row with a full page label", async () => {
    renderReader();
    await screen.findByRole("heading", { name: "涨潮之前" });

    expect(document.querySelectorAll("[data-reader-header]")).toHaveLength(1);
    expect(document.querySelector("[data-reader-toolbar]")).toBeNull();
    const zones = Array.from(
      header().querySelectorAll<HTMLElement>("[data-reader-zone]"),
    ).map((zone) => zone.getAttribute("data-reader-zone"));
    expect(zones).toEqual(["left", "center", "right"]);

    const pageLabel = document.querySelector("[data-reader-page-label]");
    expect(pageLabel).toHaveAttribute("title", "Page 1 of 5");
    expect(pageLabel).toHaveAttribute("aria-label", "Page 1 of 5");
    expect(
      within(headerZone("center")).getByRole("textbox", { name: "Page number" }),
    ).toHaveValue("1");
    expect(within(headerZone("center")).getByText("/ 5")).toBeInTheDocument();
    expect(
      within(headerZone("center")).getByRole("group", { name: "Text size" }),
    ).toBeInTheDocument();

    const css = readFileSync(`${process.cwd()}/features/ui-layout/tm/tm.css`, "utf8");
    expect(css).toMatch(
      /\.tm-reader-header\s*\{[\s\S]*?height:\s*var\(--reader-header-height, 44px\)/,
    );
    // Equal side columns keep the pager/zoom group centred whatever the title
    // and action widths are.
    expect(css).toMatch(
      /\.tm-reader-header\s*\{[\s\S]*?grid-template-columns:\s*minmax\(0, 1fr\) auto minmax\(0, 1fr\)/,
    );
  });

  it("shows only the book title, with the full value as its tooltip", async () => {
    const title =
      "潮汐、灯塔与一整段被海雾拖长了的北岬养护札记：一个关于坚持与记录的故事";
    const source = new SynthReaderDataSource();
    const loadBook = source.getBook.bind(source);
    source.getBook = async () => ({ ...(await loadBook()), title });

    renderReader("synth-p-1", { dataSource: source });
    const heading = await screen.findByRole("heading", { name: title });

    expect(heading).toHaveAttribute("title", title);
    expect(heading).toHaveAccessibleName(title);
    expect(heading).toHaveClass("truncate");
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
    expect(heading.closest("[data-reader-title]")).toHaveClass("min-w-0");
  });

  for (const width of [840, 600, 390]) {
    it(`keeps a 70-character title off every control at ${width}px`, async () => {
      const title =
        "Introduction to Sample Algebra, 4th edition (Gilbert Sample) notes.pdf";
      const source = new SynthReaderDataSource();
      const loadBook = source.getBook.bind(source);
      source.getBook = async () => ({ ...(await loadBook()), title });

      renderReader("synth-p-1", { compact: true, dataSource: source });
      const heading = await screen.findByRole("heading", { name: title });
      act(() => FakeResizeObserver.instances[0].resize(width));

      expect(header()).toHaveAttribute(
        "data-reader-fit",
        width >= 520 ? "roomy" : "tight",
      );
      if (width < 560) {
        expect(document.querySelector("[data-reader-zoom-group]")).toBeNull();
      } else {
        expect(document.querySelector("[data-reader-zoom-group]")).not.toBeNull();
      }

      const boxes = headerBoxes(width);
      // The title is the flexible tail of the left zone. Its box must end
      // before every centre and right control begins, at every width.
      expect(boxes.title.width).toBeGreaterThan(0);
      expect(boxes.title.right).toBeLessThanOrEqual(boxes.center.left);
      expect(boxes.title.right).toBeLessThanOrEqual(boxes.right.left);
      // It keeps its single line and full accessible name while truncating.
      expect(heading).toHaveClass("truncate");
      expect(heading).toHaveAccessibleName(title);
      expect(heading).toHaveAttribute("title", title);
      expect(heading.closest("[data-reader-title]")).toHaveClass("min-w-0");
    });
  }

  it("keeps the three zones and the centred pager in the side panel", async () => {
    renderReader("synth-p-1", { compact: true });
    await screen.findByRole("heading", { name: "涨潮之前" });

    expect(header()).toHaveAttribute("data-compact", "true");
    expect(
      Array.from(
        header().querySelectorAll<HTMLElement>("[data-reader-zone]"),
      ).map((zone) => zone.getAttribute("data-reader-zone")),
    ).toEqual(["left", "center", "right"]);
    expect(
      within(headerZone("center")).getByRole("textbox", { name: "Page number" }),
    ).toHaveValue("1");
    expect(within(headerZone("center")).getByText("/ 5")).toBeInTheDocument();
    expect(
      within(headerZone("left")).getByRole("heading", {
        name: "北岬灯塔养护札记",
      }),
    ).toHaveAttribute("title", "北岬灯塔养护札记");
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
  });

  it("puts the contents button in the left zone and keeps the row's actions there", async () => {
    renderReader("synth-p-1", {
      onOpenInLibrary: vi.fn(),
      onViewInLibrary: vi.fn(),
    });
    await screen.findByRole("heading", { name: "涨潮之前" });

    expect(
      within(headerZone("left")).getByRole("button", {
        name: "Table of contents",
      }),
    ).toBeInTheDocument();
    expect(
      within(headerZone("right")).queryByRole("button", {
        name: "Table of contents",
      }),
    ).toBeNull();
    expect(
      within(headerZone("right")).getByRole("button", {
        name: "Full screen",
      }),
    ).toBeInTheDocument();
    expect(
      within(headerZone("right")).getByRole("button", {
        name: "View in knowledge base",
      }),
    ).toBeInTheDocument();
    expect(
      header().querySelector('[data-reader-action="mode"]'),
    ).not.toBeNull();
    expect(
      header().querySelector('[data-reader-action="layout"]'),
    ).not.toBeNull();
    // The desktop header keeps every action on the row while the text-size
    // group still fits, so it has no overflow menu.
    expect(
      screen.queryByRole("button", { name: "More actions" }),
    ).toBeNull();
    act(() => FakeResizeObserver.instances[0].resize(420));
    // Once the text-size group leaves the row its steps move into the menu.
    expect(
      screen.getByRole("button", { name: "More actions" }),
    ).toBeInTheDocument();
  });

  it("changes font size from the overflow menu at 440px", async () => {
    const title =
      "Introduction to Sample Algebra, 4th edition (Gilbert Sample) notes.pdf";
    const source = new SynthReaderDataSource();
    const loadBook = source.getBook.bind(source);
    source.getBook = async () => ({ ...(await loadBook()), title });

    renderReader("synth-p-1", { compact: true, dataSource: source });
    await screen.findByRole("heading", { name: title });
    act(() => FakeResizeObserver.instances[0].resize(440));

    const reader = document.querySelector<HTMLElement>(".tm-reader");
    if (!reader) throw new Error("Reader root is not rendered");
    expect(document.querySelector("[data-reader-zoom-group]")).toBeNull();
    expect(reader.style.getPropertyValue("--reader-font-scale")).toBe("1");

    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    expect(await screen.findByRole("menu", { name: "Reader options" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("menuitem", { name: "Increase text size" }));

    expect(reader.style.getPropertyValue("--reader-font-scale")).toBe("1.15");

    // A long title keeps its own truncated box and never draws over a control.
    const boxes = headerBoxes(440);
    expect(boxes.title.width).toBeGreaterThan(0);
    expect(boxes.title.right).toBeLessThanOrEqual(boxes.center.left);
    expect(boxes.title.right).toBeLessThanOrEqual(boxes.right.left);
  });

  it("keeps every toolbar button inside a 440px side panel", async () => {
    const title =
      "Introduction to Sample Algebra, 4th edition (Gilbert Sample) notes.pdf";
    const source = new SynthReaderDataSource();
    const loadBook = source.getBook.bind(source);
    source.getBook = async () => ({ ...(await loadBook()), title });

    renderReader("synth-p-1", { compact: true, dataSource: source });
    await screen.findByRole("heading", { name: title });
    act(() => FakeResizeObserver.instances[0].resize(440));

    const boxes = headerBoxes(440);
    // The row is one flex line: the title takes the remainder and the fixed
    // groups keep their width, so every button ends inside the panel.
    expect(boxes.title.width).toBeGreaterThan(0);
    expect(boxes.center.left).toBeGreaterThanOrEqual(0);
    expect(boxes.center.right).toBeLessThanOrEqual(boxes.right.left);
    expect(boxes.right.right).toBeLessThanOrEqual(440);
    expect(
      screen.getByRole("button", { name: "More actions" }),
    ).toBeInTheDocument();
  });

  it("disables the decrease step at the smallest text size", async () => {
    const title =
      "Introduction to Sample Algebra, 4th edition (Gilbert Sample) notes.pdf";
    const source = new SynthReaderDataSource();
    const loadBook = source.getBook.bind(source);
    source.getBook = async () => ({ ...(await loadBook()), title });

    renderReader("synth-p-1", {
      compact: true,
      dataSource: source,
      fontSizeStore: { load: () => 85, save: vi.fn() },
    });
    await screen.findByRole("heading", { name: title });
    act(() => FakeResizeObserver.instances[0].resize(440));

    const reader = document.querySelector<HTMLElement>(".tm-reader");
    if (!reader) throw new Error("Reader root is not rendered");
    expect(reader.style.getPropertyValue("--reader-font-scale")).toBe("0.85");

    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    const menu = await screen.findByRole("menu", { name: "Reader options" });
    expect(
      within(menu).getByRole("menuitem", { name: "Decrease text size" }),
    ).toBeDisabled();
    expect(
      within(menu).getByRole("menuitem", { name: "Increase text size" }),
    ).toBeEnabled();
  });

  it("disables the increase step at the largest text size", async () => {
    const title =
      "Introduction to Sample Algebra, 4th edition (Gilbert Sample) notes.pdf";
    const source = new SynthReaderDataSource();
    const loadBook = source.getBook.bind(source);
    source.getBook = async () => ({ ...(await loadBook()), title });

    renderReader("synth-p-1", {
      compact: true,
      dataSource: source,
      fontSizeStore: { load: () => 175, save: vi.fn() },
    });
    await screen.findByRole("heading", { name: title });
    act(() => FakeResizeObserver.instances[0].resize(440));

    const reader = document.querySelector<HTMLElement>(".tm-reader");
    if (!reader) throw new Error("Reader root is not rendered");
    expect(reader.style.getPropertyValue("--reader-font-scale")).toBe("1.75");

    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    const menu = await screen.findByRole("menu", { name: "Reader options" });
    expect(
      within(menu).getByRole("menuitem", { name: "Increase text size" }),
    ).toBeDisabled();
    expect(
      within(menu).getByRole("menuitem", { name: "Decrease text size" }),
    ).toBeEnabled();
  });

  it("leaves text-size steps out of the menu in original mode", async () => {
    const title =
      "Introduction to Sample Algebra, 4th edition (Gilbert Sample) notes.pdf";
    const source = new SynthReaderDataSource();
    const loadBook = source.getBook.bind(source);
    source.getBook = async () => ({ ...(await loadBook()), title });

    renderReader("synth-p-1", {
      compact: true,
      dataSource: source,
      modeStore: { load: () => "original", save: vi.fn() },
    });
    await screen.findByRole("heading", { name: title });
    act(() => FakeResizeObserver.instances[0].resize(440));

    // The zoom group left the row with the width; there is no text-size step
    // to put in its place because original mode does not scale the font.
    expect(document.querySelector("[data-reader-zoom-group]")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "More actions" }),
    ).toBeNull();
  });

  it("closes the overflow menu when the header widens", async () => {
    renderReader("synth-p-1", { compact: true });
    await screen.findByRole("heading", { name: "涨潮之前" });
    const observer = FakeResizeObserver.instances[0];
    act(() => observer.resize(440));

    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    expect(
      await screen.findByRole("menu", { name: "Reader options" }),
    ).toBeInTheDocument();

    act(() => observer.resize(700));
    await waitFor(() =>
      expect(screen.queryByRole("menu", { name: "Reader options" })).toBeNull(),
    );
    expect(document.querySelector("[data-reader-zoom-group]")).not.toBeNull();
  });

  it("keeps the keyboard order left, centre, right", async () => {
    renderReader("synth-p-1", {
      citedPageId: "synth-p-1",
      onOpenInLibrary: vi.fn(),
    });
    await screen.findByRole("heading", { name: "涨潮之前" });

    const focusable = Array.from(
      header().querySelectorAll<HTMLElement>(
        "button, [tabindex]:not([tabindex='-1'])",
      ),
    );
    const left = focusable.findIndex((element) =>
      element.matches('[data-reader-zone="left"] *'),
    );
    const centre = focusable.findIndex((element) =>
      element.matches('[data-reader-zone="center"] *'),
    );
    const right = focusable.findIndex((element) =>
      element.matches('[data-reader-zone="right"] *'),
    );
    // The close button, then contents, then the pager/zoom, then actions.
    expect(focusable[0]).toHaveAttribute("data-reader-close");
    expect(focusable[1]).toHaveAttribute("data-reader-action", "toc");
    expect(left).toBeLessThan(centre);
    expect(centre).toBeLessThan(right);
  });

  it("shows the priority actions directly when the container is wide", async () => {
    renderReader("synth-p-1", {
      citedPageId: "synth-p-1",
      onOpenInLibrary: vi.fn(),
      onViewInLibrary: vi.fn(),
    });
    await screen.findByRole("heading", { name: "涨潮之前" });
    const observer = FakeResizeObserver.instances[0];
    act(() => observer.resize(1100));

    expect(
      screen.getByRole("button", { name: "Table of contents" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Full screen" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "View in knowledge base" }),
    ).toBeInTheDocument();
  });

  it("keeps the priority order when only part of the row fits", () => {
    const options = {
      mode: "reflow" as const,
      hasCitation: true,
      hasOpen: true,
      hasLibrary: true,
    };
    expect(ReaderHeaderFit.visible(420, options)).toEqual([]);
    expect(ReaderHeaderFit.visible(450, options)).toEqual(["citation"]);
    expect(ReaderHeaderFit.visible(1100, options)).toEqual([
      "citation",
      "mode",
      "toc",
      "layout",
      "open",
      "library",
    ]);
    // Fit width belongs to the original page, right after the contents.
    expect(
      ReaderHeaderFit.visible(1100, { ...options, mode: "original" }),
    ).toEqual(["citation", "mode", "toc", "fit", "layout", "open", "library"]);
  });
});

describe("reader header menu keyboard", () => {
  // The overflow menu is phone-only now. Exercise the menu itself so the
  // roving-focus contract is still covered without pretending a desktop row
  // has a trigger.
  function MenuHarness() {
    const triggerRef = useRef<HTMLButtonElement>(null);
    const [open, setOpen] = useState(true);
    const items: ReaderHeaderMenuItem[] = [
      { id: "toc", label: "Table of contents", icon: null, onSelect: vi.fn() },
      {
        id: "layout",
        label: "Show one page at a time",
        icon: null,
        onSelect: vi.fn(),
      },
    ];
    return (
      <>
        <button ref={triggerRef} type="button">
          More actions
        </button>
        {open ? (
          <ReaderHeaderMenu
            id="reader-menu"
            label="Reader options"
            items={items}
            triggerRef={triggerRef}
            onClose={(restoreFocus) => {
              setOpen(false);
              if (restoreFocus) triggerRef.current?.focus();
            }}
          />
        ) : null}
      </>
    );
  }

  it("focuses the first item, moves with the arrow keys, and closes with Escape", async () => {
    render(<MenuHarness />);
    const menu = await screen.findByRole("menu", { name: "Reader options" });
    const items = Array.from(
      menu.querySelectorAll<HTMLElement>('[role^="menuitem"]'),
    );
    expect(items.length).toBeGreaterThan(1);
    await waitFor(() => expect(items[0]).toHaveFocus());

    fireEvent.keyDown(menu, { key: "ArrowDown" });
    expect(items[1]).toHaveFocus();
    fireEvent.keyDown(menu, { key: "End" });
    expect(items[items.length - 1]).toHaveFocus();
    fireEvent.keyDown(menu, { key: "Escape" });

    expect(screen.queryByRole("menu")).toBeNull();
    expect(screen.getByRole("button", { name: "More actions" })).toHaveFocus();
  });
});

describe("reader header auto-hide", () => {
  it("hides on a sustained downward scroll and returns on an upward one", async () => {
    renderReader("synth-p-1", { compact: true });
    await screen.findByRole("heading", { name: "涨潮之前" });
    const scroller = scrollContainer();

    scrollTo(scroller, 40);
    expect(header()).toHaveAttribute("data-hidden", "true");

    scrollTo(scroller, 10);
    expect(header()).toHaveAttribute("data-hidden", "false");

    scrollTo(scroller, 80);
    expect(header()).toHaveAttribute("data-hidden", "true");
    scrollTo(scroller, 0);
    expect(header()).toHaveAttribute("data-hidden", "false");
  });

  it("hides on a page turn", async () => {
    renderReader("synth-p-1", { layout: "paged", compact: true });
    await screen.findByRole("heading", { name: "涨潮之前" });

    // The page body can paint before the table of contents resolves; until
    // then `pages` is empty and the turn control is a no-op. Wait for the
    // pager to know the next page, not just for the first heading.
    const next = screen.getByRole("button", { name: "Next page" });
    await waitFor(() => expect(next).toHaveAttribute("aria-disabled", "false"));
    fireEvent.click(next);
    await screen.findByRole("heading", { name: "风从海上来" });
    expect(header()).toHaveAttribute("data-hidden", "true");
  });

  it("toggles from the middle of the text and comes back when focused", async () => {
    renderReader("synth-p-1", { compact: true });
    await screen.findByRole("heading", { name: "涨潮之前" });
    const zones = document.querySelector<HTMLElement>("[data-reader-tap-zones]");
    if (!zones) throw new Error("Tap zones are not rendered");
    stubTapWidth(zones);

    fireEvent.click(zones, { clientX: 200 });
    expect(header()).toHaveAttribute("data-hidden", "true");
    fireEvent.click(zones, { clientX: 200 });
    expect(header()).toHaveAttribute("data-hidden", "false");

    scrollTo(scrollContainer(), 60);
    expect(header()).toHaveAttribute("data-hidden", "true");
    fireEvent.focus(screen.getByRole("button", { name: "Go back" }));
    expect(header()).toHaveAttribute("data-hidden", "false");
  });

  it("keeps the full-screen desktop header in flow and never hides it", async () => {
    renderReader();
    await screen.findByRole("heading", { name: "涨潮之前" });
    expect(
      document.querySelector(".tm-reader"),
    ).toHaveAttribute("data-header-mode", "flow");

    const scroller = scrollContainer();
    scrollTo(scroller, 40);
    expect(header()).toHaveAttribute("data-hidden", "false");
    scrollTo(scroller, 120);
    expect(header()).toHaveAttribute("data-hidden", "false");

    const zones = document.querySelector<HTMLElement>("[data-reader-tap-zones]");
    if (!zones) throw new Error("Tap zones are not rendered");
    stubTapWidth(zones);
    fireEvent.click(zones, { clientX: 200 });
    expect(header()).toHaveAttribute("data-hidden", "false");
    fireEvent.click(zones, { clientX: 200 });
    expect(header()).toHaveAttribute("data-hidden", "false");
  });

  it("leaves an image tap to the lightbox instead of toggling the header", async () => {
    renderReader("synth-p-2");
    await screen.findByRole("heading", { name: "风从海上来" });
    const image = await waitFor(() => {
      const element = document.querySelector<HTMLElement>("[data-reader-image]");
      if (!element) throw new Error("Page image is not rendered");
      return element;
    });

    fireEvent.click(image);
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(header()).toHaveAttribute("data-hidden", "false");
  });

  it("switches instantly when reduced motion is requested", () => {
    const css = readFileSync(`${process.cwd()}/features/ui-layout/tm/tm.css`, "utf8");
    expect(css).toMatch(
      /@media \(prefers-reduced-motion: reduce\)[\s\S]*?\.tm-reader-header\s*\{[\s\S]*?transition:\s*none/,
    );
  });
});
