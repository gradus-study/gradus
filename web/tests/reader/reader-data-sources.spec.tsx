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

  it("refreshes metadata at a new open on the shared source and caches within that open", async () => {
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
    const availability = vi.fn().mockResolvedValue({
      isPdf: true,
      openingIndex: "latest",
    });
    const source = new ExistingApiReaderDataSource(
      load,
      undefined,
      undefined,
      availability,
    );
    const bookId = encodeReaderBookId("math kb", "doc-refresh-1");
    const firstLifecycle = Symbol("first-open");
    source.beginOpen(bookId, firstLifecycle);
    // React StrictMode replays effect setup with the same lifecycle identity.
    source.beginOpen(bookId, firstLifecycle);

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

    const sameOpen = await source.getBook(bookId);
    expect(sameOpen.title).toBe("Original");
    expect(load).toHaveBeenCalledTimes(1);

    const secondLifecycle = Symbol("second-open");
    source.beginOpen(bookId, secondLifecycle);
    const [renamed, concurrentReopen] = await Promise.all([
      source.getBook(bookId),
      source.getBook(bookId),
    ]);
    expect(renamed.title).toBe("Renamed PDF");
    expect(concurrentReopen.title).toBe("Renamed PDF");
    expect(renamed.originalPdfUrl).toContain("doc-refresh-1");
    expect(load).toHaveBeenCalledTimes(2);

    const stillRenamed = await source.getBook(bookId);
    expect(stillRenamed.title).toBe("Renamed PDF");
    expect(load).toHaveBeenCalledTimes(2);

    availability.mockResolvedValue({ isPdf: false });
    source.beginOpen(bookId, Symbol("third-open"));
    const changedType = await source.getBook(bookId);
    expect(changedType.title).toBe("Renamed presentation");
    expect(changedType.originalPdfUrl).toBeNull();
    expect(load).toHaveBeenCalledTimes(3);
  });

  it("starts a new request for a new open while the prior request is pending", async () => {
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

    source.beginOpen(bookId, Symbol("old-open"));
    const oldRead = source.getBook(bookId);
    source.beginOpen(bookId, Symbol("new-open"));
    const [newRead, concurrentNewRead] = [
      source.getBook(bookId),
      source.getBook(bookId),
    ];
    expect(load).toHaveBeenCalledTimes(2);
    newRequest.resolve(record("New"));
    expect((await newRead).title).toBe("New");
    expect((await concurrentNewRead).title).toBe("New");
    oldRequest.resolve(record("Old"));
    expect((await oldRead).title).toBe("Old");

    const cachedNewRead = await source.getBook(bookId);
    expect(cachedNewRead.title).toBe("New");
    expect(load).toHaveBeenCalledTimes(2);
  });

  it("keeps a pending TOC in the same open across StrictMode effect replay", async () => {
    type Record = {
      kbName: string;
      documentKey: string;
      documentId: string;
      title: string;
      authors: string[];
      language: string | null;
      pageCount: number | null;
    };
    let resolveRecord!: (record: Record) => void;
    const load = vi.fn(
      () =>
        new Promise<Record>((resolve) => {
          resolveRecord = resolve;
        }),
    );
    const source = new ExistingApiReaderDataSource(load);
    const bookId = encodeReaderBookId("math kb", "doc-replay");
    const lifecycle = Symbol("reader-open");
    source.beginOpen(bookId, lifecycle);
    const pendingToc = source.getToc(bookId);

    // React replays this effect setup without starting a new logical open.
    source.beginOpen(bookId, lifecycle);
    resolveRecord({
      kbName: "math kb",
      documentKey: "unit/replay.pdf",
      documentId: "doc-replay",
      title: "Replay PDF",
      authors: [],
      language: null,
      pageCount: 4,
    });

    await expect(pendingToc).resolves.toMatchObject({
      bookId,
      pages: [{ id: "1" }, { id: "2" }, { id: "3" }, { id: "4" }],
    });
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("keeps the new PPT slide source when old lifecycle metadata arrives late", async () => {
    type Record = {
      kbName: string;
      documentId: string;
      documentKey: string;
      title: string;
      authors: string[];
      language: string | null;
      pageCount: number | null;
    };
    let resolveOld!: (record: Record) => void;
    const oldRecord = new Promise<Record>((resolve) => {
      resolveOld = resolve;
    });
    const newRecord: Record = {
      kbName: "math kb",
      documentId: "doc-new",
      documentKey: "unit/new.pptx",
      title: "New slides",
      authors: [],
      language: null,
      pageCount: 1,
    };
    const load = vi
      .fn()
      .mockReturnValueOnce(oldRecord)
      .mockResolvedValueOnce(newRecord);
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        status: 206,
        headers: new Headers({
          "content-type":
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
          etag: '"slides-v1"',
        }),
      })),
    );
    const source = new ExistingApiReaderDataSource(load);
    const bookId = encodeReaderBookId("math kb", "doc-new");
    try {
      source.beginOpen(bookId, Symbol("old"));
      const oldBook = source.getBook(bookId);
      const oldToc = source.getToc(bookId);
      const oldPage = source.getPage(bookId, "1");

      source.beginOpen(bookId, Symbol("new"));
      expect((await source.getBook(bookId)).title).toBe("new.pptx");
      expect(source.fileName(bookId)).toBe("new.pptx");

      resolveOld({
        ...newRecord,
        documentId: "doc-old",
        documentKey: "unit/old.pptx",
        title: "Old slides",
      });
      await Promise.all([oldBook, oldToc, oldPage]);

      expect(source.fileName(bookId)).toBe("new.pptx");
      expect((await source.getBook(bookId)).title).toBe("new.pptx");
      expect(source.fileName(bookId)).toBe("new.pptx");
    } finally {
      source.dispose();
      vi.unstubAllGlobals();
    }
  });

  it("rebuilds slide sources after a renamed or moved record, but reuses them within one open", async () => {
    const scenarios = [
      {
        refreshed: {
          kbName: "math kb",
          documentId: "doc-slides-1",
          documentKey: "unit/renamed.pptx",
          title: "Renamed slides",
          authors: [],
          language: null,
          pageCount: 1,
        },
      },
      {
        refreshed: {
          kbName: "physics kb",
          documentId: "doc-slides-moved",
          documentKey: "unit/original.pptx",
          title: "Moved slides",
          authors: [],
          language: null,
          pageCount: 1,
        },
      },
    ];
    for (const { refreshed } of scenarios) {
      const load = vi
        .fn()
        .mockResolvedValueOnce({
          kbName: "math kb",
          documentId: "doc-slides-1",
          documentKey: "unit/original.pptx",
          title: "Original slides",
          authors: [],
          language: null,
          pageCount: 1,
        })
        .mockResolvedValueOnce(refreshed);
      const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
        const url = input instanceof Request ? input.url : String(input);
        if (url.includes("/api/file-preview/pdf?")) {
          return {
            ok: true,
            status: 200,
            headers: new Headers({ "content-type": "application/pdf" }),
            blob: async () => new Blob(["preview"]),
          };
        }
        return {
          ok: true,
          status: 206,
          headers: new Headers({
            "content-type": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            etag: '"slides-v1"',
          }),
        };
      });
      vi.stubGlobal("fetch", fetchMock);
      const createObjectURL = vi
        .spyOn(URL, "createObjectURL")
        .mockReturnValue("blob:slides-preview");
      const source = new ExistingApiReaderDataSource(load);
      try {
        const bookId = encodeReaderBookId("math kb", "doc-slides-1");
        source.beginOpen(bookId, Symbol("slides-first-open"));

        const first = await source.getBook(bookId);
        const sameLifecycleRead = await source.getBook(bookId);
        expect(first.title).toBe("original.pptx");
        expect(sameLifecycleRead.originalPdfUrl).toBe("blob:slides-preview");
        expect(load).toHaveBeenCalledTimes(1);
        expect(
          fetchMock.mock.calls.filter(([url]) =>
            (url instanceof Request ? url.url : String(url)).includes(
              "/api/file-preview/pdf?",
            ),
          ),
        ).toHaveLength(1);

        source.beginOpen(bookId, Symbol("slides-reopen"));
        const reopened = await source.getBook(bookId);
        expect(reopened.title).toBe(refreshed.documentKey.split("/").pop());
        expect(reopened.originalPdfUrl).toBe("blob:slides-preview");
        expect(source.fileName(bookId)).toBe(refreshed.documentKey.split("/").pop());
        expect(load).toHaveBeenCalledTimes(2);

        const fileRequests = fetchMock.mock.calls
          .map(([url]) => (url instanceof Request ? url.url : String(url)))
          .filter((url) => url.includes("/documents/") && url.endsWith("/file"));
        expect(
          fileRequests.some((url) =>
            url.includes(
              "/api/knowledge-bases/math%20kb/documents/doc-slides-1/file",
            ),
          ),
        ).toBe(true);
        const refreshedFileUrl =
          `/api/knowledge-bases/${encodeURIComponent(refreshed.kbName)}` +
          `/documents/${encodeURIComponent(refreshed.documentId)}/file`;
        expect(fileRequests.some((url) => url.includes(refreshedFileUrl))).toBe(true);
        const previewRequests = fetchMock.mock.calls
          .map(([url]) => (url instanceof Request ? url.url : String(url)))
          .filter((url) => url.includes("/api/file-preview/pdf?"));
        expect(previewRequests).toHaveLength(2);
        expect(
          new URL(previewRequests[1], "http://reader.test").searchParams.get(
            "source",
          ),
        ).toBe(refreshedFileUrl);
      } finally {
        source.dispose();
        createObjectURL.mockRestore();
        vi.unstubAllGlobals();
      }
    }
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
