// MIT-licensed project file (not derived from DeepTutor sources).
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, vi } from "vitest";

import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { initI18n } from "@/i18n/init";
import {
  encodeReaderBookId,
  ExistingApiReaderDataSource,
  LocalReaderLayoutStore,
  ReaderBookCatalog,
  ReaderBookCatalogApi,
  ReaderBookCatalogHttpError,
  type CatalogBookRecord,
  type ReaderCatalogToc,
} from "@/lib/reader";
import { readerTest as it, settleReaderPages } from "./helpers/reader";

initI18n("en");

const BOOK_ID = encodeReaderBookId("books", "unit/source.pdf");

const RECORD = {
  kbName: "books",
  documentKey: "unit/source.pdf",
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
    { title: "第二节 方法", level: 2, start_page: 5, end_page: 8 },
    { title: "第二章 进阶", level: 1, start_page: 10, end_page: 20 },
    { title: "第三节 应用", level: 2, start_page: 10, end_page: 20 },
  ],
};

const LONG_CATALOG = {
  kb_name: "books",
  document_key: "unit/source.pdf",
  page_count: 290,
  source: "tree_catalog",
  truncated: false,
  sections: [
    { title: "第一章 起点", level: 1, start_page: 1, end_page: 99 },
    { title: "第一节 概念", level: 2, start_page: 1, end_page: 99 },
    { title: "第二章 进阶", level: 1, start_page: 100, end_page: 290 },
    { title: "第二节 方法", level: 2, start_page: 100, end_page: 290 },
  ],
};

function sourceWith(
  payload: unknown,
  loadCatalog: () => Promise<CatalogBookRecord> = async () => RECORD,
) {
  return new ExistingApiReaderDataSource(loadCatalog, async () => payload);
}

function parsed(payload: unknown): ReaderCatalogToc {
  const catalog = ReaderBookCatalog.fromPayload(payload);
  if (!catalog) throw new Error("fixture must yield a catalog");
  return catalog;
}

describe("the catalog table of contents", () => {
  afterEach(async () => {
    await settleReaderPages();
    cleanup();
  });

  it("accepts an outline-built catalog as well as the inferred one", () => {
    const catalog = parsed({ ...CATALOG, source: "pdf_outline" });

    expect(catalog.chapters.map((chapter) => chapter.title)).toEqual([
      "第一章 起点",
      "第二章 进阶",
    ]);
  });

  it("builds chapters with their sections and keeps the reading page list", async () => {
    const dataSource = sourceWith(CATALOG);
    const toc = await dataSource.getToc(BOOK_ID);
    const catalog = await dataSource.getTocCatalog(BOOK_ID);

    // The first paint is the page list; the drawer upgrades to this tree.
    expect(toc.catalog).toBeUndefined();
    expect(toc.pages.map((page) => page.id)).toEqual(
      Array.from({ length: 20 }, (_, index) => String(index + 1)),
    );
    expect(catalog?.chapters.map((chapter) => chapter.title)).toEqual([
      "第一章 起点",
      "第二章 进阶",
    ]);
    expect(
      catalog?.chapters[0].sections.map((section) => [
        section.title,
        section.page,
      ]),
    ).toEqual([
      ["第一节 概念", 1],
      ["第二节 方法", 5],
    ]);
    expect(catalog?.truncated).toBe(false);
    // The upgrade never drops pages the metadata already listed.
    expect(
      ReaderBookCatalog.toToc(BOOK_ID, catalog as ReaderCatalogToc, 20).pages,
    ).toHaveLength(20);
  });

  it("falls back to pages when the catalog source is none", async () => {
    const dataSource = sourceWith(
      { source: "none", sections: [], page_count: 12, truncated: false },
      async () => ({ ...RECORD, pageCount: 12 }),
    );
    const toc = await dataSource.getToc(BOOK_ID);

    expect(toc.catalog).toBeUndefined();
    expect(toc.pages).toHaveLength(12);
    await expect(dataSource.getTocCatalog(BOOK_ID)).resolves.toBeNull();
  });

  it("falls back to pages when the catalog has no sections", async () => {
    const dataSource = sourceWith(
      { source: "tree_catalog", sections: [], page_count: 9, truncated: false },
      async () => ({ ...RECORD, pageCount: 9 }),
    );
    const toc = await dataSource.getToc(BOOK_ID);

    expect(toc.catalog).toBeUndefined();
    expect(toc.pages).toHaveLength(9);
    await expect(dataSource.getTocCatalog(BOOK_ID)).resolves.toBeNull();
  });

  it("treats an unparseable payload as no catalog, not a failure", async () => {
    const dataSource = sourceWith("unreachable", async () => ({
      ...RECORD,
      pageCount: 7,
    }));
    const toc = await dataSource.getToc(BOOK_ID);

    expect(toc.catalog).toBeUndefined();
    expect(toc.pages).toHaveLength(7);
    await expect(dataSource.getTocCatalog(BOOK_ID)).resolves.toBeNull();
    // The endpoint answered; it just had no tree to give.
    expect(dataSource.tocCatalogFailed(BOOK_ID)).toBe(false);
    expect(dataSource.tocCatalogPermanent(BOOK_ID)).toBe(false);
  });

  it("marks a loader that rejects as retryable and keeps the pages", async () => {
    const rejecting = new ExistingApiReaderDataSource(
      async () => RECORD,
      async () => {
        throw new TypeError("Failed to fetch");
      },
    );

    await expect(rejecting.getToc(BOOK_ID)).resolves.toMatchObject({
      bookId: BOOK_ID,
    });
    await expect(rejecting.getTocCatalog(BOOK_ID)).resolves.toBeNull();
    expect(rejecting.tocCatalogFailed(BOOK_ID)).toBe(true);
    expect(rejecting.tocCatalogPermanent(BOOK_ID)).toBe(false);
  });

  it("marks a 5xx or 429 as retryable and a 4xx as permanent", async () => {
    for (const status of [503, 429]) {
      const transient = new ExistingApiReaderDataSource(
        async () => RECORD,
        async () => {
          throw new ReaderBookCatalogHttpError(status);
        },
      );
      await expect(transient.getTocCatalog(BOOK_ID)).resolves.toBeNull();
      expect(transient.tocCatalogFailed(BOOK_ID)).toBe(true);
      expect(transient.tocCatalogPermanent(BOOK_ID)).toBe(false);
    }

    for (const status of [404, 409, 422]) {
      const permanent = new ExistingApiReaderDataSource(
        async () => RECORD,
        async () => {
          throw new ReaderBookCatalogHttpError(status);
        },
      );
      await expect(permanent.getTocCatalog(BOOK_ID)).resolves.toBeNull();
      expect(permanent.tocCatalogFailed(BOOK_ID)).toBe(false);
      expect(permanent.tocCatalogPermanent(BOOK_ID)).toBe(true);
    }
  });

  it("loads the catalog independently of the metadata request", async () => {
    const dataSource = new ExistingApiReaderDataSource(
      async () => {
        throw new Error("catalogue down");
      },
      async () => CATALOG,
    );

    await expect(dataSource.getToc(BOOK_ID)).rejects.toThrow("catalogue down");
    const catalog = await dataSource.getTocCatalog(BOOK_ID);
    expect(catalog?.chapters).toHaveLength(2);
    expect(
      ReaderBookCatalog.toToc(BOOK_ID, catalog as ReaderCatalogToc, 0).pages,
    ).toHaveLength(20);
  });

  it("does not wait for a slow catalog before listing pages", async () => {
    let release: ((payload: unknown) => void) | undefined;
    const slowCatalog = new Promise<unknown>((resolve) => {
      release = resolve;
    });
    const dataSource = new ExistingApiReaderDataSource(
      async () => RECORD,
      () => slowCatalog,
    );

    const toc = await dataSource.getToc(BOOK_ID);
    expect(toc.catalog).toBeUndefined();
    expect(toc.pages).toHaveLength(20);

    release?.(CATALOG);
    const catalog = await dataSource.getTocCatalog(BOOK_ID);
    expect(catalog?.chapters).toHaveLength(2);
  });

  it("makes one request whose deadline covers the backend build", async () => {
    vi.useFakeTimers();
    try {
      let calls = 0;
      const dataSource = new ExistingApiReaderDataSource(
        async () => RECORD,
        () => {
          calls += 1;
          return new Promise<unknown>(() => {});
        },
      );
      const catalog = dataSource.getTocCatalog(BOOK_ID);
      // The client deadline has to outlast 60_000 ms, the backend's
      // `TreeCatalogBuilder.BUILD_TIMEOUT_SECONDS` in
      // deeptutor/services/rag/pipelines/cheap_first/tree_fallback.py;
      // no second request may be sent while that build is still running.
      expect(ReaderBookCatalogApi.REQUEST_TIMEOUT_MS).toBeGreaterThan(60_000);
      await vi.advanceTimersByTimeAsync(8_000);
      expect(calls).toBe(1);
      await vi.advanceTimersByTimeAsync(60_000);
      expect(calls).toBe(1);
      await vi.advanceTimersByTimeAsync(
        ReaderBookCatalogApi.REQUEST_TIMEOUT_MS - 68_000,
      );
      await expect(catalog).resolves.toBeNull();
      expect(calls).toBe(1);
      expect(dataSource.tocCatalogFailed(BOOK_ID)).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });

  it("retries a failed catalog instead of caching the miss", async () => {
    vi.useFakeTimers();
    try {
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
      const first = dataSource.getTocCatalog(BOOK_ID);
      await vi.advanceTimersByTimeAsync(ReaderBookCatalogApi.REQUEST_TIMEOUT_MS);
      await expect(first).resolves.toBeNull();
      // The timeout is one request; no automatic second request follows.
      expect(calls).toBe(1);

      // The failure dropped the entry, so asking again reaches the endpoint
      // rather than serving the miss for the rest of the session.
      const second = await dataSource.getTocCatalog(BOOK_ID);
      expect(calls).toBe(2);
      expect(second?.chapters).toHaveLength(2);
      expect(dataSource.tocCatalogFailed(BOOK_ID)).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("computes the current chapter on boundaries and leaves gaps empty", () => {
    const catalog = parsed(CATALOG);
    const titleAt = (page: number | null) =>
      ReaderBookCatalog.currentChapter(catalog, page)?.title ?? null;

    expect(titleAt(1)).toBe("第一章 起点");
    expect(titleAt(8)).toBe("第一章 起点");
    expect(titleAt(9)).toBeNull();
    expect(titleAt(10)).toBe("第二章 进阶");
    expect(titleAt(20)).toBe("第二章 进阶");
    expect(titleAt(21)).toBeNull();
    expect(titleAt(0)).toBeNull();
    expect(titleAt(null)).toBeNull();
  });

  it("shares one in-flight request between concurrent callers", async () => {
    let calls = 0;
    let release: ((payload: unknown) => void) | undefined;
    const dataSource = new ExistingApiReaderDataSource(
      async () => RECORD,
      () => {
        calls += 1;
        return new Promise<unknown>((resolve) => {
          release = resolve;
        });
      },
    );

    const first = dataSource.getTocCatalog(BOOK_ID);
    const second = dataSource.getTocCatalog(BOOK_ID);
    expect(calls).toBe(1);

    release?.(CATALOG);
    await expect(first).resolves.not.toBeNull();
    await expect(second).resolves.not.toBeNull();
    expect(calls).toBe(1);
  });

  it("ends an open chapter before the next start and runs the last to the end", () => {
    const catalog = parsed({
      source: "tree_catalog",
      page_count: 30,
      truncated: false,
      sections: [
        { title: "第一章", level: 1, start_page: 1, end_page: null },
        { title: "第二章", level: 1, start_page: 10, end_page: null },
      ],
    });
    const titleAt = (page: number) =>
      ReaderBookCatalog.currentChapter(catalog, page)?.title ?? null;

    expect(titleAt(1)).toBe("第一章");
    expect(titleAt(9)).toBe("第一章");
    expect(titleAt(10)).toBe("第二章");
    expect(titleAt(30)).toBe("第二章");
    expect(titleAt(31)).toBeNull();
  });

  it("does not extend a truncated catalog's open last chapter", () => {
    const catalog = parsed({
      source: "tree_catalog",
      page_count: 30,
      truncated: true,
      sections: [
        { title: "第一章", level: 1, start_page: 1, end_page: 5 },
        { title: "第二章", level: 1, start_page: 10, end_page: null },
      ],
    });
    const titleAt = (page: number) =>
      ReaderBookCatalog.currentChapter(catalog, page)?.title ?? null;

    // The explicit close still bounds the first chapter, and the gap
    // after it stays empty.
    expect(titleAt(5)).toBe("第一章");
    expect(titleAt(6)).toBeNull();
    // The list was clipped before the last chapter closed, so no later page
    // is proven to belong to it, including the reported page count.
    expect(titleAt(10)).toBeNull();
    expect(titleAt(30)).toBeNull();
  });

  it("keeps Markdown titles without inventing pages", async () => {
    const payload = {
      source: "tree_catalog",
      page_count: null,
      truncated: false,
      sections: [
        { title: "安装", level: 2, start_page: null, end_page: null },
        { title: "配置", level: 2, start_page: null, end_page: null },
      ],
    };
    const dataSource = sourceWith(payload, async () => ({
      ...RECORD,
      pageCount: null,
    }));
    const toc = await dataSource.getToc(BOOK_ID);
    const catalog = await dataSource.getTocCatalog(BOOK_ID);

    expect(toc.pages).toHaveLength(1);
    expect(catalog?.chapters).toHaveLength(1);
    expect(catalog?.chapters[0].title).toBe("");
    expect(catalog?.chapters[0].sections.map((section) => section.page)).toEqual([
      null,
      null,
    ]);
    expect(ReaderBookCatalog.currentChapter(catalog, 1)).toBeNull();
  });
});

describe("the reader drawer with a catalog", () => {
  afterEach(async () => {
    await settleReaderPages();
    cleanup();
  });

  function pageLabel(): string | null {
    const input = document.querySelector<HTMLInputElement>(
      "[data-reader-page-input]",
    );
    const total = document.querySelector("[data-reader-page-total]")?.textContent ?? "";
    if (!input) return null;
    return `${input.value}/${total.replace("/", "").trim()}`;
  }

  function pageInput(): HTMLInputElement {
    return screen.getByRole("textbox", { name: "Page number" }) as HTMLInputElement;
  }

  function openDrawer(): void {
    fireEvent.click(screen.getByRole("button", { name: "Table of contents" }));
  }

  it("mounts the desktop full-page reader with the drawer closed and opens it from the header", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="1"
        userId="drawer-closed-at-mount"
      />,
    );
    await waitFor(() => expect(pageLabel()).toBe("1/20"));

    const toggle = screen.getByRole("button", { name: "Table of contents" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(document.querySelector("[data-reader-toc]")).toBeNull();
    expect(
      screen.queryByRole("navigation", { name: "Table of contents" }),
    ).toBeNull();

    fireEvent.click(toggle);
    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    expect(nav).toBeInTheDocument();
    expect(toggle).toHaveAttribute("aria-expanded", "true");
  });

  it("jumps to 200 on Enter and marks the chapter and section in the drawer", async () => {
    const user = userEvent.setup();
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(LONG_CATALOG)}
        initialPageId="1"
        userId="scroll-jump"
      />,
    );
    openDrawer();
    await waitFor(() => expect(pageLabel()).toBe("1/290"));

    const input = pageInput();
    await user.click(input);
    // Focusing selects the current number, so typing replaces it.
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe(input.value.length);
    await user.keyboard("200{Enter}");

    await waitFor(() => expect(pageLabel()).toBe("200/290"));
    const nav = screen.getByRole("navigation", { name: "Table of contents" });
    const chapter = await within(nav).findByRole("button", {
      name: "第二章 进阶",
    });
    await waitFor(() =>
      expect(chapter).toHaveAttribute("aria-current", "location"),
    );
    expect(
      within(nav).getByRole("button", { name: "第二节 方法" }),
    ).toHaveAttribute("aria-current", "page");
    // The chapter that gained the reading position opened on its own; the one
    // that lost it folded back to its title.
    expect(
      within(nav).queryByRole("button", { name: "第一节 概念" }),
    ).toBeNull();
    expect(
      within(nav).getByRole("button", {
        name: "Show sections for 第一章 起点",
      }),
    ).toHaveAttribute("aria-expanded", "false");
    expect(
      within(nav).getByRole("button", {
        name: "Hide sections for 第二章 进阶",
      }),
    ).toHaveAttribute("aria-expanded", "true");
    // The header always names only the book; the chapter lives in the drawer.
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
  });

  it("clamps a typed page above the book to the last page", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(LONG_CATALOG)}
        initialPageId="1"
        userId="clamped-jump"
      />,
    );
    openDrawer();
    await waitFor(() => expect(pageLabel()).toBe("1/290"));

    fireEvent.change(pageInput(), { target: { value: "9999" } });
    fireEvent.keyDown(pageInput(), { key: "Enter" });
    await waitFor(() => expect(pageLabel()).toBe("290/290"));
  });

  it("reverts non-numeric text, Escape and blur to the current page", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(LONG_CATALOG)}
        initialPageId="1"
        userId="reverted-jump"
      />,
    );
    openDrawer();
    await waitFor(() => expect(pageLabel()).toBe("1/290"));

    fireEvent.change(pageInput(), { target: { value: "abc" } });
    fireEvent.keyDown(pageInput(), { key: "Enter" });
    expect(pageInput().value).toBe("1");
    expect(pageLabel()).toBe("1/290");

    fireEvent.change(pageInput(), { target: { value: "15" } });
    fireEvent.keyDown(pageInput(), { key: "Escape" });
    expect(pageInput().value).toBe("1");

    fireEvent.change(pageInput(), { target: { value: "22" } });
    fireEvent.blur(pageInput());
    expect(pageInput().value).toBe("1");
    expect(pageLabel()).toBe("1/290");
  });

  it("has no page-jump row in the drawer", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="1"
        userId="drawer-no-jump"
      />,
    );
    openDrawer();
    await screen.findByRole("navigation", { name: "Table of contents" });
    const drawer = document.querySelector<HTMLElement>("[data-reader-toc]");
    expect(drawer).not.toBeNull();
    expect(drawer?.querySelector("[data-reader-toc-jump]")).toBeNull();
    expect(within(drawer as HTMLElement).queryByText("Jump to page")).toBeNull();
    expect(within(drawer as HTMLElement).queryByRole("button", { name: "Go" })).toBeNull();
  });

  it("jumps to a typed page in paged mode and submits with Enter", async () => {
    new LocalReaderLayoutStore().save("paged-jump", BOOK_ID, "paged");
    const user = userEvent.setup();
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="1"
        userId="paged-jump"
      />,
    );
    await waitFor(() => expect(pageLabel()).toBe("1/20"));

    await user.type(pageInput(), "7{Enter}");
    await waitFor(() => expect(pageLabel()).toBe("7/20"));
  });

  it("draws chapters, sections and the truncated row, and opens a section", async () => {
    const dataSource = sourceWith({ ...CATALOG, truncated: true });
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={dataSource}
        initialPageId="3"
        userId="learner-1"
      />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    // The catalog upgrades the same drawer after the page list's first paint.
    expect(
      await within(nav).findByRole("button", { name: "第一章 起点" }),
    ).toBeInTheDocument();
    expect(
      within(nav).getByRole("button", { name: "第一章 起点" }),
    ).toHaveAttribute("aria-current", "location");
    expect(
      within(nav).getByRole("button", { name: "第一节 概念" }),
    ).toBeInTheDocument();
    // Only the chapter at the reading position opens; the next chapter keeps
    // its sections folded until its own disclosure control is used.
    expect(
      within(nav).queryByRole("button", { name: "第三节 应用" }),
    ).toBeNull();
    expect(
      within(nav).getByRole("button", {
        name: "Show sections for 第二章 进阶",
      }),
    ).toHaveAttribute("aria-expanded", "false");
    expect(
      within(nav).getByText("Table of contents truncated"),
    ).toBeInTheDocument();

    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
    expect(pageLabel()).toBe("3/20");

    // Flush the loader's effects before paging: the URL-sync effect must not
    // still be pending when the drawer click changes the page.
    await act(async () => {
      await Promise.resolve();
    });
    fireEvent.click(within(nav).getByRole("button", { name: "第二节 方法" }));
    await waitFor(() => expect(pageLabel()).toBe("5/20"));
  });

  it("folds away every non-current chapter and opens one from its chevron", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="3"
        userId="chapter-fold"
      />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    await within(nav).findByRole("button", { name: "第二章 进阶" });
    expect(
      within(nav).getByRole("button", { name: "第一节 概念" }),
    ).toBeInTheDocument();
    expect(
      within(nav).getByRole("button", { name: "第二节 方法" }),
    ).toBeInTheDocument();
    expect(
      within(nav).queryByRole("button", { name: "第三节 应用" }),
    ).toBeNull();

    const disclosure = within(nav).getByRole("button", {
      name: "Show sections for 第二章 进阶",
    });
    expect(disclosure).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(disclosure);

    // The chevron only unfolds; the page stays where the learner was.
    expect(pageLabel()).toBe("3/20");
    expect(
      within(nav).getByRole("button", { name: "第三节 应用" }),
    ).toBeInTheDocument();
    expect(
      within(nav).getByRole("button", {
        name: "Hide sections for 第二章 进阶",
      }),
    ).toHaveAttribute("aria-expanded", "true");

    await act(async () => {
      await Promise.resolve();
    });
    fireEvent.click(within(nav).getByRole("button", { name: "第二章 进阶" }));
    await waitFor(() => expect(pageLabel()).toBe("10/20"));
    expect(
      within(nav).getByRole("button", { name: "第二章 进阶" }),
    ).toHaveAttribute("aria-current", "location");
    expect(
      within(nav).getByRole("button", { name: "第三节 应用" }),
    ).toHaveAttribute("aria-current", "page");
  });

  it("puts the chevron before the title and aligns chapters without sections", async () => {
    const payload = {
      source: "tree_catalog",
      page_count: 20,
      truncated: false,
      sections: [
        { title: "第一章 起点", level: 1, start_page: 1, end_page: 4 },
        { title: "第一节 概念", level: 2, start_page: 1, end_page: 2 },
        { title: "第二章 进阶", level: 1, start_page: 5, end_page: 12 },
        { title: "第二节 方法", level: 2, start_page: 5, end_page: 12 },
        { title: "第三章 附录", level: 1, start_page: 13, end_page: 20 },
      ],
    };
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(payload)}
        initialPageId="1"
        userId="chapter-chevron-order"
      />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    await within(nav).findByRole("button", { name: "第一章 起点" });

    // Like a standard tree view, the disclosure control comes first.
    const firstToggle = within(nav).getByRole("button", {
      name: "Hide sections for 第一章 起点",
    });
    const firstTitle = within(nav).getByRole("button", {
      name: "第一章 起点",
    });
    expect(firstTitle.previousElementSibling).toBe(firstToggle);

    const secondToggle = within(nav).getByRole("button", {
      name: "Show sections for 第二章 进阶",
    });
    const secondTitle = within(nav).getByRole("button", {
      name: "第二章 进阶",
    });
    expect(secondTitle.previousElementSibling).toBe(secondToggle);
    expect(secondToggle.querySelector("svg")).not.toHaveClass("rotate-90");
    expect(secondToggle.querySelector("svg")).toHaveClass(
      "motion-reduce:transition-none",
    );

    // A flat chapter reserves the same leading slot, so its title lines up
    // with chapters that do have a disclosure control.
    const flatTitle = within(nav).getByRole("button", {
      name: "第三章 附录",
    });
    const flatSpacer = flatTitle.previousElementSibling;
    expect(flatSpacer).not.toBeNull();
    expect(flatSpacer).toHaveClass("h-6", "w-6", "shrink-0");
    expect(secondToggle).toHaveClass("h-6", "w-6", "shrink-0");
    expect(flatSpacer?.tagName).toBe("SPAN");

    fireEvent.click(secondToggle);
    expect(
      within(nav).getByRole("button", { name: "第二节 方法" }),
    ).toBeInTheDocument();
    expect(secondToggle).toHaveAttribute("aria-expanded", "true");
    expect(secondToggle.querySelector("svg")).toHaveClass("rotate-90");
    expect(secondToggle.querySelector("svg")).toHaveClass(
      "motion-reduce:transition-none",
    );
  });

  it("toggles a chapter with the keyboard and keeps learner-expanded chapters open", async () => {
    const user = userEvent.setup();
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="3"
        userId="chapter-keyboard"
      />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    await within(nav).findByRole("button", { name: "第二章 进阶" });
    const disclosure = within(nav).getByRole("button", {
      name: "Show sections for 第二章 进阶",
    });
    disclosure.focus();
    await user.keyboard("{Enter}");
    expect(
      within(nav).getByRole("button", { name: "第三节 应用" }),
    ).toBeInTheDocument();
    await user.keyboard(" ");
    expect(
      within(nav).queryByRole("button", { name: "第三节 应用" }),
    ).toBeNull();

    // Expand the second chapter by hand, then move the reading position into
    // it: the first chapter folds away, but the learner's choice survives.
    await user.click(
      within(nav).getByRole("button", {
        name: "Show sections for 第二章 进阶",
      }),
    );
    fireEvent.change(pageInput(), { target: { value: "12" } });
    fireEvent.keyDown(pageInput(), { key: "Enter" });
    await waitFor(() => expect(pageLabel()).toBe("12/20"));
    expect(
      within(nav).queryByRole("button", { name: "第一节 概念" }),
    ).toBeNull();
    expect(
      within(nav).getByRole("button", { name: "第三节 应用" }),
    ).toBeInTheDocument();

    // A chapter the learner opened is exempt from the automatic fold when the
    // reading position moves on.
    await user.click(
      within(nav).getByRole("button", {
        name: "Show sections for 第一章 起点",
      }),
    );
    fireEvent.change(pageInput(), { target: { value: "20" } });
    fireEvent.keyDown(pageInput(), { key: "Enter" });
    await waitFor(() => expect(pageLabel()).toBe("20/20"));
    expect(
      within(nav).getByRole("button", { name: "第一节 概念" }),
    ).toBeInTheDocument();
  });

  it("keeps a flat chapter catalog without disclosure controls", async () => {
    const payload = {
      source: "tree_catalog",
      page_count: 20,
      truncated: false,
      sections: [
        { title: "第一章 起点", level: 1, start_page: 1, end_page: 8 },
        { title: "第二章 进阶", level: 1, start_page: 10, end_page: 20 },
      ],
    };
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(payload)}
        initialPageId="3"
        userId="flat-chapters"
      />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    expect(
      await within(nav).findByRole("button", { name: "第一章 起点" }),
    ).toBeInTheDocument();
    expect(
      within(nav).getByRole("button", { name: "第二章 进阶" }),
    ).toBeInTheDocument();
    expect(
      document.querySelectorAll("[data-reader-toc-chapter-toggle]"),
    ).toHaveLength(0);
  });

  it("shows the generating state while the catalog is loading, then chapters", async () => {
    let release: ((payload: unknown) => void) | undefined;
    const slowCatalog = new Promise<unknown>((resolve) => {
      release = resolve;
    });
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={
          new ExistingApiReaderDataSource(async () => RECORD, () => slowCatalog)
        }
        initialPageId="1"
      />,
    );
    openDrawer();

    // The reading column has its pages, but the drawer never lists page
    // numbers: until the tree arrives it shows the build state.
    await waitFor(() => expect(pageLabel()).toBe("1/20"));
    const nav = screen.getByRole("navigation", { name: "Table of contents" });
    expect(
      within(nav).getByRole("status"),
    ).toHaveTextContent("Generating the table of contents…");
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
    expect(document.querySelector("[data-reader-toc-catalog-retry]")).toBeNull();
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
      <ReaderScreen bookId={BOOK_ID} dataSource={sourceWith(payload)} initialPageId="1" />,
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
        await vi.advanceTimersByTimeAsync(ReaderBookCatalogApi.REQUEST_TIMEOUT_MS);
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
      expect(document.querySelector("[data-reader-toc-catalog-retry]")).toBeNull();
      expect(
        within(
          screen.getByRole("navigation", { name: "Table of contents" }),
        ).getByRole("button", { name: "第一章 起点" }),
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
        <div
          data-testid="shell"
          style={{ height: 600, overflow: "auto" }}
        >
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

  it("shows the empty state without a retry when the catalog is refused", async () => {
    let calls = 0;
    const dataSource = new ExistingApiReaderDataSource(
      async () => RECORD,
      async () => {
        calls += 1;
        throw new ReaderBookCatalogHttpError(422);
      },
    );
    const flush = async () => {
      for (let tick = 0; tick < 5; tick += 1) {
        await act(async () => {
          await Promise.resolve();
        });
      }
    };
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={dataSource}
        initialPageId="1"
        userId="toc-permanent"
      />,
    );
    openDrawer();
    // The refusal is recorded by the source; the drawer then mirrors it.
    await waitFor(() => expect(dataSource.tocCatalogPermanent(BOOK_ID)).toBe(true));
    await flush();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    expect(
      within(nav).getByText("This book has no table of contents."),
    ).toBeInTheDocument();
    expect(within(nav).queryByRole("button", { name: "Page 1" })).toBeNull();
    expect(document.querySelector("[data-reader-toc-tree]")).toBeNull();
    // A refusal is not an error the learner can retry away.
    expect(document.querySelector("[data-reader-toc-catalog-retry]")).toBeNull();
    expect(calls).toBe(1);

    const toggle = screen.getByRole("button", { name: "Table of contents" });
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    await flush();
    expect(calls).toBe(1);
  });

  it("ignores a stale catalog answer after switching books", async () => {
    const otherBook = encodeReaderBookId("books", "unit/other.pdf");
    const otherCatalog = {
      kb_name: "books",
      document_key: "unit/other.pdf",
      page_count: 20,
      source: "tree_catalog",
      truncated: false,
      sections: [{ title: "另一章", level: 1, start_page: 1, end_page: 20 }],
    };
    let rejectFirst: ((error: unknown) => void) | undefined;
    const dataSource = new ExistingApiReaderDataSource(
      async () => RECORD,
      (ref) =>
        ref.documentKey === "unit/source.pdf"
          ? new Promise<unknown>((_, reject) => {
              rejectFirst = reject;
            })
          : Promise.resolve(otherCatalog),
    );
    const { rerender } = render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={dataSource}
        initialPageId="1"
        userId="stale-catalog"
      />,
    );
    openDrawer();
    await waitFor(() => expect(pageLabel()).toBe("1/20"));
    await waitFor(() => expect(rejectFirst).toBeDefined());

    rerender(
      <ReaderScreen
        bookId={otherBook}
        dataSource={dataSource}
        initialPageId="1"
        userId="stale-catalog"
      />,
    );
    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    expect(await within(nav).findByRole("button", { name: "另一章" })).toBeInTheDocument();

    // The replaced book's request fails late; its failure belongs to that
    // book, not to the one the drawer is showing now.
    await act(async () => {
      rejectFirst?.(new TypeError("Failed to fetch"));
    });
    await waitFor(() => expect(dataSource.tocCatalogFailed(BOOK_ID)).toBe(true));
    await act(async () => {
      await Promise.resolve();
    });
    expect(document.querySelector("[data-reader-toc-catalog-error]")).toBeNull();
    expect(within(nav).getByRole("button", { name: "另一章" })).toBeInTheDocument();
  });

  it("renders a chapter without a page as plain text", async () => {
    const payload = {
      source: "tree_catalog",
      page_count: null,
      truncated: false,
      sections: [
        { title: "书稿", level: 1, start_page: null, end_page: null },
        { title: "安装", level: 2, start_page: null, end_page: null },
      ],
    };
    render(
      <ReaderScreen bookId={BOOK_ID} dataSource={sourceWith(payload)} initialPageId="1" />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    // A chapter the catalog cannot place on a page is a heading, not a
    // button that silently ignores the click.
    expect(await within(nav).findByText("书稿")).toBeInTheDocument();
    expect(within(nav).queryByRole("button", { name: "书稿" })).toBeNull();
    expect(within(nav).queryByRole("button", { name: "安装" })).toBeNull();
  });

  it("restores the new book's page when the book changes", async () => {
    const otherBook = encodeReaderBookId("books", "unit/other.pdf");
    const dataSource = sourceWith(CATALOG);
    const { rerender } = render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={dataSource}
        initialPageId="1"
        userId="book-change"
      />,
    );
    await waitFor(() => expect(pageLabel()).toBe("1/20"));

    fireEvent.change(pageInput(), { target: { value: "21" } });
    expect(pageInput().value).toBe("21");

    rerender(
      <ReaderScreen
        bookId={otherBook}
        dataSource={dataSource}
        initialPageId="1"
        userId="book-change"
      />,
    );
    await waitFor(() => expect(pageLabel()).toBe("1/20"));
    expect(pageInput().value).toBe("1");
  });

  it("keeps the full-page header to the book title while the drawer marks the chapter", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="1"
        userId="chapter-line"
      />,
    );
    await waitFor(() => expect(pageLabel()).toBe("1/20"));
    openDrawer();

    const nav = screen.getByRole("navigation", { name: "Table of contents" });
    const chapter = await within(nav).findByRole("button", {
      name: "第一章 起点",
    });
    await waitFor(() =>
      expect(chapter).toHaveAttribute("aria-current", "location"),
    );
    // The book title is the only header line; the chapter stays in the drawer.
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
    expect(
      screen.getByRole("heading", { name: "合成书" }),
    ).toHaveAttribute("title", "合成书");
  });

  it("marks no chapter in front matter and marks the chapter after a page change", async () => {
    const pageCatalog = {
      kb_name: "books",
      document_key: "unit/source.pdf",
      page_count: 290,
      source: "tree_catalog",
      truncated: false,
      sections: [
        { title: "4G, LTE-Advanced Pro and The Road to 5G", level: 2, start_page: 1, end_page: 12 },
        { title: "CHAPTER 1 INTRODUCTION", level: 1, start_page: 13, end_page: 17 },
        { title: "1.1 1G AND 2G—VOICE-CENTRIC TECHNOLOGIES", level: 2, start_page: 13, end_page: 17 },
        { title: "CHAPTER 2 SPECTRUM REGULATION", level: 1, start_page: 18, end_page: 290 },
      ],
    };
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(pageCatalog)}
        initialPageId="1"
        userId="chapter-front-matter"
      />,
    );
    openDrawer();
    await waitFor(() => expect(pageLabel()).toBe("1/290"));

    const nav = screen.getByRole("navigation", { name: "Table of contents" });
    await within(nav).findByRole("button", { name: "CHAPTER 1 INTRODUCTION" });
    // The cover/front matter before the first chapter has no chapter name.
    expect(
      within(nav)
        .getAllByRole("button")
        .filter((button) => button.getAttribute("aria-current") === "location"),
    ).toHaveLength(0);

    fireEvent.change(pageInput(), { target: { value: "14" } });
    fireEvent.keyDown(pageInput(), { key: "Enter" });
    await waitFor(() => expect(pageLabel()).toBe("14/290"));
    await waitFor(() =>
      expect(
        within(nav).getByRole("button", { name: "CHAPTER 1 INTRODUCTION" }),
      ).toHaveAttribute("aria-current", "location"),
    );
    expect(
      within(nav).getByRole("button", {
        name: "1.1 1G AND 2G—VOICE-CENTRIC TECHNOLOGIES",
      }),
    ).toHaveAttribute("aria-current", "page");
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
  });

  it("keeps the side-panel header to the book title and the chapter in the drawer", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="1"
        userId="chapter-line-panel"
        compact
      />,
    );
    await waitFor(() => expect(pageLabel()).toBe("1/20"));

    // Open the drawer so the catalog really arrived; the header still keeps
    // its single title line in the narrow panel.
    fireEvent.click(screen.getByRole("button", { name: "Table of contents" }));
    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    const chapter = await within(nav).findByRole("button", {
      name: "第一章 起点",
    });
    await waitFor(() =>
      expect(chapter).toHaveAttribute("aria-current", "location"),
    );
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
    expect(
      screen.getByRole("heading", { name: "合成书" }),
    ).toHaveAttribute("title", "合成书");
  });
});
