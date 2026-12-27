// MIT-licensed project file (not derived from DeepTutor sources).
import { cleanup } from "@testing-library/react";
import { afterEach, describe, expect, vi } from "vitest";
import {
  ExistingApiReaderDataSource,
  ReaderBookCatalog,
  ReaderBookCatalogApi,
  ReaderBookCatalogHttpError,
  type ReaderCatalogToc,
} from "@/lib/reader";
import { readerTest as it, settleReaderPages } from "../helpers/reader";
import {
  BOOK_ID,
  CATALOG,
  RECORD,
  parsed,
  sourceWith,
} from "../helpers/reader-catalog-fixtures";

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
      // deeptutor/services/rag/pipelines/library_search/tree_fallback.py;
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
      await vi.advanceTimersByTimeAsync(
        ReaderBookCatalogApi.REQUEST_TIMEOUT_MS,
      );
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
    expect(
      catalog?.chapters[0].sections.map((section) => section.page),
    ).toEqual([null, null]);
    expect(ReaderBookCatalog.currentChapter(catalog, 1)).toBeNull();
  });
});
