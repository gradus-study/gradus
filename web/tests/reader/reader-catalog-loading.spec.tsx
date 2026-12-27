// MIT-licensed project file (not derived from DeepTutor sources).
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { describe, expect, vi } from "vitest";
import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import {
  encodeReaderBookId,
  ExistingApiReaderDataSource,
  ReaderBookCatalogApi,
  ReaderBookCatalogHttpError,
} from "@/lib/reader";
import { readerTest as it, settleReaderPages } from "../helpers/reader";
import {
  BOOK_ID,
  CATALOG,
  RECORD,
  openDrawer,
  pageLabel,
  setupReaderDrawerCleanup,
  sourceWith,
} from "../helpers/reader-catalog-fixtures";

describe("the reader drawer with a catalog", () => {
  setupReaderDrawerCleanup();

  it("shows the generating state while the catalog is loading, then chapters", async () => {
    let release: ((payload: unknown) => void) | undefined;
    const slowCatalog = new Promise<unknown>((resolve) => {
      release = resolve;
    });
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={
          new ExistingApiReaderDataSource(
            async () => RECORD,
            () => slowCatalog,
          )
        }
        initialPageId="1"
      />,
    );
    openDrawer();

    // The reading column has its pages, but the drawer never lists page
    // numbers: until the tree arrives it shows the build state.
    await waitFor(() => expect(pageLabel()).toBe("1/20"));
    const nav = screen.getByRole("navigation", { name: "Table of contents" });
    expect(within(nav).getByRole("status")).toHaveTextContent(
      "Generating the table of contents…",
    );
    expect(within(nav).queryByRole("button", { name: "Page 1" })).toBeNull();
    expect(document.querySelector("[data-reader-toc-tree]")).toBeNull();

    await act(async () => {
      release?.(CATALOG);
    });
    await waitFor(() =>
      expect(document.querySelector("[data-reader-toc-tree]")).not.toBeNull(),
    );
    expect(within(nav).queryByRole("status")).toBeNull();
    expect(
      within(nav).getByRole("button", { name: "第一章 起点" }),
    ).toBeInTheDocument();
  });

  it("shows the empty state when the book has no chapter catalog", async () => {
    const dataSource = sourceWith(
      { source: "none", sections: [], page_count: 12, truncated: false },
      async () => ({ ...RECORD, pageCount: 12 }),
    );
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={dataSource}
        initialPageId="1"
        userId="toc-none"
      />,
    );
    openDrawer();

    await waitFor(() => expect(pageLabel()).toBe("1/12"));
    const nav = screen.getByRole("navigation", { name: "Table of contents" });
    expect(
      await within(nav).findByText("This book has no table of contents."),
    ).toBeInTheDocument();
    expect(within(nav).queryByRole("button", { name: "Page 1" })).toBeNull();
    expect(document.querySelector("[data-reader-toc-tree]")).toBeNull();
    // "No catalog" is an answer, not a failure the learner can retry away.
    expect(
      document.querySelector("[data-reader-toc-catalog-retry]"),
    ).toBeNull();
  });

  it("keeps the generating state through a 503 Retry-After, then draws chapters", async () => {
    let calls = 0;
    const dataSource = new ExistingApiReaderDataSource(
      async () => RECORD,
      async () => {
        calls += 1;
        if (calls === 1) {
          throw new ReaderBookCatalogHttpError(503, 1_000);
        }
        return CATALOG;
      },
    );
    const flush = async () => {
      for (let tick = 0; tick < 5; tick += 1) {
        await act(async () => {
          await vi.advanceTimersByTimeAsync(0);
        });
      }
    };
    vi.useFakeTimers();
    try {
      render(
        <ReaderScreen
          bookId={BOOK_ID}
          dataSource={dataSource}
          initialPageId="1"
          userId="toc-retry-after"
        />,
      );
      openDrawer();
      await flush();
      const nav = screen.getByRole("navigation", { name: "Table of contents" });
      expect(within(nav).getByRole("status")).toHaveTextContent(
        "Generating the table of contents…",
      );
      expect(calls).toBe(1);

      // The server asked for a second; the drawer keeps its generating
      // state instead of falling back to a page list or an error.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(999);
      });
      await flush();
      expect(within(nav).getByRole("status")).toHaveTextContent(
        "Generating the table of contents…",
      );
      expect(calls).toBe(1);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      await flush();
      expect(calls).toBe(2);
      expect(document.querySelector("[data-reader-toc-tree]")).not.toBeNull();
      expect(
        within(nav).getByRole("button", { name: "第一章 起点" }),
      ).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps Markdown section titles as plain text without pages", async () => {
    const payload = {
      source: "tree_catalog",
      page_count: null,
      truncated: false,
      sections: [
        { title: "安装", level: 2, start_page: null, end_page: null },
        { title: "配置", level: 2, start_page: null, end_page: null },
      ],
    };
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(payload)}
        initialPageId="1"
      />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    // The section-located titles arrive with the tree and stay readable but
    // not clickable.
    expect(await within(nav).findByText("安装")).toBeInTheDocument();
    expect(within(nav).queryByRole("button", { name: "安装" })).toBeNull();
    expect(within(nav).queryByRole("button", { name: "配置" })).toBeNull();
    // A section-only catalog is the flat case: nothing to fold away.
    expect(
      document.querySelectorAll("[data-reader-toc-chapter-toggle]"),
    ).toHaveLength(0);
  });

  it("shows an empty state with retry when the catalog finally fails", async () => {
    let calls = 0;
    const dataSource = new ExistingApiReaderDataSource(
      async () => RECORD,
      () => {
        calls += 1;
        return calls === 1
          ? new Promise<unknown>(() => {})
          : Promise.resolve(CATALOG);
      },
    );
    const flush = async () => {
      for (let tick = 0; tick < 5; tick += 1) {
        await act(async () => {
          await vi.advanceTimersByTimeAsync(0);
        });
      }
    };
    vi.useFakeTimers();
    try {
      render(
        <ReaderScreen
          bookId={BOOK_ID}
          dataSource={dataSource}
          initialPageId="1"
          userId="toc-inline-retry"
        />,
      );
      openDrawer();
      await flush();

      // The one deadline passes: the drawer says the catalog failed to load
      // and offers its retry, never a page list.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(
          ReaderBookCatalogApi.REQUEST_TIMEOUT_MS,
        );
      });
      await flush();

      expect(calls).toBe(1);
      expect(document.querySelector("[data-reader-toc-tree]")).toBeNull();
      const nav = screen.getByRole("navigation", { name: "Table of contents" });
      expect(
        within(nav).getByText("Couldn't load the table of contents."),
      ).toBeInTheDocument();
      expect(
        within(nav).queryByText("This book has no table of contents."),
      ).toBeNull();
      expect(within(nav).queryByRole("button", { name: "Page 1" })).toBeNull();
      const retry = document.querySelector(
        "[data-reader-toc-catalog-retry]",
      ) as HTMLElement | null;
      expect(retry).not.toBeNull();

      // The drawer never closed; its own retry asks again and upgrades it.
      fireEvent.click(retry as HTMLElement);
      await flush();
      expect(calls).toBe(2);
      expect(document.querySelector("[data-reader-toc-tree]")).not.toBeNull();
      expect(
        document.querySelector("[data-reader-toc-catalog-retry]"),
      ).toBeNull();
      expect(
        within(
          screen.getByRole("navigation", { name: "Table of contents" }),
        ).getByRole("button", {
          name: "第一章 起点",
        }),
      ).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not start a second build while a retry is in flight", async () => {
    let calls = 0;
    let releaseRetry: ((payload: unknown) => void) | undefined;
    const dataSource = new ExistingApiReaderDataSource(
      async () => RECORD,
      () => {
        calls += 1;
        return calls === 1
          ? Promise.reject(new TypeError("Failed to fetch"))
          : new Promise<unknown>((resolve) => {
              releaseRetry = resolve;
            });
      },
    );
    const loadSpy = vi.spyOn(dataSource, "getTocCatalog");
    const flush = async () => {
      for (let tick = 0; tick < 5; tick += 1) {
        await act(async () => {
          await vi.advanceTimersByTimeAsync(0);
        });
      }
    };
    vi.useFakeTimers();
    try {
      render(
        <ReaderScreen
          bookId={BOOK_ID}
          dataSource={dataSource}
          initialPageId="1"
          userId="toc-single-retry"
        />,
      );
      openDrawer();
      await flush();
      expect(loadSpy).toHaveBeenCalledTimes(1);

      const retry = document.querySelector(
        "[data-reader-toc-catalog-retry]",
      ) as HTMLElement | null;
      expect(retry).not.toBeNull();
      fireEvent.click(retry as HTMLElement);
      await flush();
      expect(loadSpy).toHaveBeenCalledTimes(2);
      expect(calls).toBe(2);

      // Reopening while that retry is still building must not ask again.
      const toggle = screen.getByRole("button", { name: "Table of contents" });
      fireEvent.click(toggle);
      fireEvent.click(toggle);
      await flush();
      expect(loadSpy).toHaveBeenCalledTimes(2);
      expect(calls).toBe(2);

      await act(async () => {
        releaseRetry?.(CATALOG);
      });
      await flush();
      expect(document.querySelector("[data-reader-toc-tree]")).not.toBeNull();
      // Timers still pending would be lost with the fake clock.
      await settleReaderPages();
    } finally {
      vi.useRealTimers();
    }
  });

  it("aborts the replaced book's catalog request", async () => {
    const otherBook = encodeReaderBookId("books", "unit/other.pdf");
    let firstSignal: AbortSignal | undefined;
    const dataSource = new ExistingApiReaderDataSource(
      async () => RECORD,
      (ref, signal) => {
        if (ref.documentKey === "unit/source.pdf") {
          firstSignal = signal;
          return new Promise<unknown>(() => {});
        }
        return Promise.resolve(CATALOG);
      },
    );
    const { rerender } = render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={dataSource}
        initialPageId="1"
        userId="abort-book-switch"
      />,
    );
    openDrawer();
    await waitFor(() => expect(pageLabel()).toBe("1/20"));
    await waitFor(() => expect(firstSignal).toBeDefined());
    expect(firstSignal?.aborted).toBe(false);

    rerender(
      <ReaderScreen
        bookId={otherBook}
        dataSource={dataSource}
        initialPageId="1"
        userId="abort-book-switch"
      />,
    );

    // The replaced book's request is cancelled, so "one build request at a
    // time" holds on the client too.
    await waitFor(() => expect(firstSignal?.aborted).toBe(true));
  });

  it("centers the current chapter in the drawer without scrolling the shell", async () => {
    let release: ((payload: unknown) => void) | undefined;
    const slowCatalog = new Promise<unknown>((resolve) => {
      release = resolve;
    });
    const scrollSpy = vi.fn();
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
      value: scrollSpy,
    });
    Object.defineProperty(Element.prototype, "scrollIntoView", {
      configurable: true,
      writable: true,
      value: intoViewSpy,
    });
    try {
      render(
        <div data-testid="shell" style={{ height: 600, overflow: "auto" }}>
          <ReaderScreen
            bookId={BOOK_ID}
            dataSource={
              new ExistingApiReaderDataSource(
                async () => RECORD,
                () => slowCatalog,
              )
            }
            initialPageId="10"
            userId="late-catalog-scroll"
          />
        </div>,
      );
      openDrawer();
      const shell = screen.getByTestId("shell");
      shell.scrollTop = 37;

      // The drawer is already open on the generating state when the tree
      // arrives, and must never list page numbers in the meantime.
      await waitFor(() => expect(pageLabel()).toBe("10/20"));
      const nav = screen.getByRole("navigation", {
        name: "Table of contents",
      });
      expect(within(nav).getByRole("status")).toHaveTextContent(
        "Generating the table of contents…",
      );
      expect(within(nav).queryByRole("button", { name: "Page 10" })).toBeNull();
      scrollSpy.mockClear();

      await act(async () => {
        release?.(CATALOG);
      });
      const chapter = await within(nav).findByRole("button", {
        name: "第二章 进阶",
      });
      const drawer = nav.closest("[data-reader-toc]");
      expect(chapter).toBeInTheDocument();
      await waitFor(() => expect(scrollSpy.mock.contexts).toContain(drawer));
      // Only the drawer scrolled: no ancestor, shell or document moved, so
      // the reader's in-flow header stays where it was.
      expect(scrollSpy).toHaveBeenCalledWith({ top: expect.any(Number) });
      expect(intoViewSpy).not.toHaveBeenCalled();
      expect(shell.scrollTop).toBe(37);
      expect(window.scrollY).toBe(0);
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
});
