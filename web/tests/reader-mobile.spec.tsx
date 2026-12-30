// MIT-licensed project file (not derived from DeepTutor sources).
import { readFileSync } from "node:fs";

import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, vi } from "vitest";

import AppShell from "@/components/layout/AppShell";
import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { initI18n } from "@/i18n/init";
import {
  encodeReaderBookId,
  ExistingApiReaderDataSource,
  SynthReaderDataSource,
} from "@/lib/reader";
import { readerTest as it, settleReaderPages } from "./helpers/reader";

initI18n("en");

const BOOK_ID = encodeReaderBookId("books", "unit/source.pdf");

const RECORD = {
  kbName: "books",
  documentKey: "unit/source.pdf",
  documentId: "doc-source-1",
  title: "合成书",
  authors: [],
  language: null,
  pageCount: 20,
};

const CATALOG = {
  kb_name: "books",
  document_key: "unit/source.pdf",
  page_count: 20,
  source: "tree_catalog",
  truncated: false,
  sections: [
    { title: "第一章 起点", level: 1, start_page: 1, end_page: 8 },
    { title: "第一节 概念", level: 2, start_page: 1, end_page: 4 },
    { title: "第二章 进阶", level: 1, start_page: 10, end_page: 20 },
  ],
};

const route = vi.hoisted(() => ({ pathname: "/learning" }));

type ResizeCallback = (
  entries: ResizeObserverEntry[],
  observer: ResizeObserver,
) => void;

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

vi.mock("next/navigation", () => ({
  usePathname: () => route.pathname,
}));

/** A phone viewport, matching the app's existing 768px drawer breakpoint. */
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
  usePhoneViewport();
  FakeResizeObserver.instances = [];
  vi.stubGlobal("ResizeObserver", FakeResizeObserver);
});

afterEach(async () => {
  // The scroll column fetches every page on mount; wait for late pages so they
  // land inside act while the tree is still mounted.
  await settleReaderPages();
  route.pathname = "/learning";
  vi.unstubAllGlobals();
});

describe("phone reader", () => {
  it("keeps one row whose first control closes the reader", async () => {
    const onBack = vi.fn();
    render(
      <ReaderScreen
        bookId="synth-lighthouse-notes"
        dataSource={new SynthReaderDataSource()}
        initialPageId="synth-p-1"
        onBack={onBack}
      />,
    );
    await screen.findByRole("heading", { name: "涨潮之前" });

    expect(document.querySelectorAll("[data-reader-header]")).toHaveLength(1);
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
    expect(
      screen.getByRole("heading", { name: "北岬灯塔养护札记" }),
    ).toHaveAttribute("title", "北岬灯塔养护札记");
    expect(screen.queryByRole("button", { name: "Go back" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Close reader" }));
    expect(onBack).toHaveBeenCalledTimes(1);
  });

  it("does not load the chapter catalog until the drawer first opens", async () => {
    const loadBookCatalog = vi.fn(async () => CATALOG);
    const dataSource = new ExistingApiReaderDataSource(
      async () => RECORD,
      loadBookCatalog,
    );
    render(
      <ReaderScreen bookId={BOOK_ID} dataSource={dataSource} initialPageId="1" />,
    );
    await waitFor(() =>
      expect(
        document.querySelector<HTMLInputElement>("[data-reader-page-input]")?.value,
      ).toBe("1"),
    );
    expect(
      document.querySelector("[data-reader-page-total]")?.textContent,
    ).toBe(" / 20");

    // The phone drawer starts closed, so nothing has asked for the tree yet.
    await waitFor(() => expect(document.querySelector("[data-reader-toc]")).toBeNull());
    expect(loadBookCatalog).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Table of contents" }));
    await waitFor(() => expect(loadBookCatalog).toHaveBeenCalledTimes(1));
    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    expect(
      await within(nav).findByRole("button", { name: "第一章 起点" }),
    ).toBeInTheDocument();
  });

  it("puts only the actions the row hid into the phone menu", async () => {
    render(
      <ReaderScreen
        bookId="synth-lighthouse-notes"
        dataSource={new SynthReaderDataSource()}
        initialPageId="synth-p-1"
      />,
    );
    await screen.findByRole("heading", { name: "涨潮之前" });

    act(() => FakeResizeObserver.instances[0].resize(360));
    // No action button fits beside the pager and zoom at phone width.
    expect(document.querySelectorAll("[data-reader-action]")).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "More actions" }));
    const menu = screen.getByRole("menu", { name: "Reader options" });
    expect(
      Array.from(menu.querySelectorAll("[data-reader-menu-item]")).map(
        (item) => item.getAttribute("data-reader-menu-item"),
      ),
    ).toEqual(["mode", "toc", "layout", "font-decrease", "font-increase"]);
    // The menu never repeats a button that is already on the row.
    for (const action of ["mode", "toc", "layout"]) {
      expect(
        document.querySelector(
          `[data-reader-header] [data-reader-action="${action}"]`,
        ),
      ).toBeNull();
    }
  });

  it("lets the reader own the phone screen instead of the Gradus bar", () => {
    route.pathname = "/learning/reader/synth-lighthouse-notes";
    const { unmount } = render(
      <AppShell sidebar={<nav>Navigation</nav>}>
        <p>Reader</p>
      </AppShell>,
    );
    expect(screen.getByRole("main")).toHaveAttribute(
      "data-reader-fullscreen",
      "true",
    );
    const css = readFileSync(`${process.cwd()}/features/ui-layout/tm/tm.css`, "utf8");
    expect(css).toMatch(
      /main\[data-reader-fullscreen="true"\] \[data-phone-bar\]\s*\{[\s\S]*?display:\s*none/,
    );
    unmount();

    route.pathname = "/learning";
    render(
      <AppShell sidebar={<nav>Navigation</nav>}>
        <p>Library</p>
      </AppShell>,
    );
    expect(screen.getByRole("main")).not.toHaveAttribute(
      "data-reader-fullscreen",
    );
  });
});
