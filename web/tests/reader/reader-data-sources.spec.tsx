// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, vi } from "vitest";
import {
  tocWithPageCount,
  tocWithRequestedPage,
} from "@/features/ui-layout/tm/reader/ReaderScreen";
import { isNativeSourcePageUrl } from "@/core/turn/source-pages";
import {
  decodeReaderBookId,
  encodeReaderBookId,
  createReaderDataSource,
  ExistingApiReaderDataSource,
  LocalReaderLayoutStore,
  LocalReaderModeStore,
  LocalReaderPositionStore,
  SynthReaderDataSource,
  type ReaderToc,
} from "@/lib/reader";
import { readerTest as it } from "../helpers/reader";
import { SYNTH_BOOK } from "../helpers/minimal-reader";

describe("reader adapters", () => {
  it("selects the synthetic source only when asked", () => {
    expect(
      createReaderDataSource(new URLSearchParams("source=synth")),
    ).toBeInstanceOf(SynthReaderDataSource);
    expect(createReaderDataSource(new URLSearchParams(""))).toBeInstanceOf(
      ExistingApiReaderDataSource,
    );
  });

  it("maps the catalogue and native source-page route to reader pages", async () => {
    const load = vi.fn(async () => ({
      kbName: "math kb",
      documentKey: "unit/source.pdf",
      documentId: "doc-linear-1",
      title: "线性代数",
      authors: ["作者"],
      language: "zh",
      pageCount: 24,
    }));
    const source = new ExistingApiReaderDataSource(load);
    const bookId = encodeReaderBookId("math kb", "doc-linear-1");

    const book = await source.getBook(bookId);
    const toc = await source.getToc(bookId);
    const page = await source.getPage(bookId, "5");

    expect(decodeReaderBookId(bookId)).toEqual({
      kbName: "math kb",
      documentId: "doc-linear-1",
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
    expect(page.imageUrl).toContain("document_id=doc-linear-1");
    expect(page.imageUrl).toContain("page=5");
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("refreshes a reopened source and merges concurrent metadata loads", async () => {
    let resolveFirst!: (record: {
      kbName: string;
      documentKey: string;
      documentId: string;
      title: string;
      authors: string[];
      language: string | null;
      pageCount: number | null;
    }) => void;
    const load = vi
      .fn()
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveFirst = resolve;
          }),
      )
      .mockResolvedValueOnce({
        kbName: "math kb",
        documentKey: "unit/renamed.pdf",
        documentId: "doc-refresh-1",
        title: "Renamed PDF",
        authors: [],
        language: null,
        pageCount: 8,
      })
      .mockResolvedValueOnce({
        kbName: "math kb",
        documentKey: "unit/renamed.docx",
        documentId: "doc-refresh-1",
        title: "Renamed presentation",
        authors: [],
        language: null,
        pageCount: 3,
      });
    const availability = vi
      .fn()
      .mockResolvedValueOnce({ isPdf: true, openingIndex: "latest" })
      .mockResolvedValueOnce({ isPdf: true, openingIndex: "latest" })
      .mockResolvedValueOnce({ isPdf: true, openingIndex: "latest" })
      .mockResolvedValueOnce({ isPdf: false });
    const source = new ExistingApiReaderDataSource(
      load,
      undefined,
      undefined,
      availability,
    );
    const bookId = encodeReaderBookId("math kb", "doc-refresh-1");

    const first = source.getBook(bookId);
    const concurrent = source.getBook(bookId);
    resolveFirst({
      kbName: "math kb",
      documentKey: "unit/original.pdf",
      documentId: "doc-refresh-1",
      title: "Original",
      authors: [],
      language: null,
      pageCount: 12,
    });
    expect((await first).title).toBe("Original");
    expect((await concurrent).title).toBe("Original");
    expect(load).toHaveBeenCalledTimes(1);

    const renamed = await source.getBook(bookId);
    expect(renamed.title).toBe("Renamed PDF");
    expect(renamed.originalPdfUrl).toContain("doc-refresh-1");
    expect(load).toHaveBeenCalledTimes(2);

    const changedType = await source.getBook(bookId);
    expect(changedType.title).toBe("Renamed presentation");
    expect(changedType.originalPdfUrl).toBeNull();
    expect(load).toHaveBeenCalledTimes(3);
  });

  it("does not let a late metadata response evict a newer in-flight refresh", async () => {
    type Record = {
      kbName: string;
      documentKey: string;
      documentId: string;
      title: string;
      authors: string[];
      language: string | null;
      pageCount: number | null;
    };
    const deferred = () => {
      let resolve!: (record: Record) => void;
      const promise = new Promise<Record>((done) => {
        resolve = done;
      });
      return { promise, resolve };
    };
    const oldRequest = deferred();
    const newRequest = deferred();
    const load = vi
      .fn()
      .mockReturnValueOnce(oldRequest.promise)
      .mockReturnValueOnce(newRequest.promise);
    const source = new ExistingApiReaderDataSource(
      load,
      undefined,
      undefined,
      vi.fn().mockResolvedValue({ isPdf: true, openingIndex: "latest" }),
    );
    const bookId = encodeReaderBookId("math kb", "doc-race-1");
    const record = (title: string): Record => ({
      kbName: "math kb",
      documentKey: `unit/${title}.pdf`,
      documentId: "doc-race-1",
      title,
      authors: [],
      language: null,
      pageCount: 1,
    });

    const oldRead = source.getBook(bookId);
    const refresh = source.isStillRecognizing(bookId);
    oldRequest.resolve(record("Old"));
    expect((await oldRead).title).toBe("Old");

    const [newRead, concurrentNewRead] = [
      source.getBook(bookId),
      source.getBook(bookId),
    ];
    expect(load).toHaveBeenCalledTimes(2);
    newRequest.resolve(record("New"));
    expect(await refresh).toBe(false);
    expect((await newRead).title).toBe("New");
    expect((await concurrentNewRead).title).toBe("New");
    expect(load).toHaveBeenCalledTimes(2);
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
            document_id: "doc-linear-1",
            path: "unit/source.pdf",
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
      const bookId = encodeReaderBookId("math kb", "doc-linear-1");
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
            document_id: "doc-main-1",
            path: "unit/main.pdf",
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
        encodeReaderBookId("math kb", "doc-main-1"),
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
        "/api/knowledge-bases/math%20kb/source-page?document_id=doc-linear-1&page=5",
      ),
    ).toBe(true);
    expect(
      isNativeSourcePageUrl("https://evil.example/source-page?page=5"),
    ).toBe(false);
    expect(
      isNativeSourcePageUrl(
        "/api/knowledge-bases/math%20kb/files/source.pdf#page=5",
      ),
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
    expect(reflow.blocks.some((block) => block.html.includes("北岬"))).toBe(
      true,
    );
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
