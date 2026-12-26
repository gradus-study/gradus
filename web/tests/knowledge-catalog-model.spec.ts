// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, describe, expect, it, vi } from "vitest";

import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import {
  BookAuthors,
  BookBibliography,
  CatalogQuery,
  KnowledgeCatalog,
} from "@/features/ui-layout/tm/knowledge/catalog-model";

import { rawBook, rawCatalog, rawLibrary } from "./knowledge-fixtures";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("KnowledgeCatalog", () => {
  it("puts the caller's own libraries before shared ones and counts all books", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        libraries: [
          rawLibrary({
            kb_id: "admin:kb:textbooks",
            name: "Textbooks",
            book_count: 14,
          }),
          rawLibrary({
            kb_id: "user:kb:mine",
            name: "Mine",
            source: "user",
            read_only: false,
            book_count: 6,
          }),
        ],
      }),
      { isAdmin: false },
    );

    expect(catalog.tabs().map((tab) => tab.id)).toEqual([
      null,
      "user:kb:mine",
      "admin:kb:textbooks",
    ]);
    expect(catalog.tabs()[0].count).toBe(20);
  });

  it("prioritises a failed recognition over work still in progress", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        libraries: [
          rawLibrary({
            ocr: { failed: 1, running: 2 },
            book_count: 3,
          }),
          rawLibrary({
            kb_id: "user:kb:pending",
            name: "Pending",
            source: "user",
            read_only: false,
            ocr: { queued: 1 },
            book_count: 1,
          }),
          rawLibrary({
            kb_id: "admin:kb:quiet",
            name: "Quiet",
            ocr: {},
            book_count: 1,
          }),
        ],
      }),
      { isAdmin: false },
    );

    expect(catalog.tabs().map((tab) => [tab.name, tab.status])).toEqual([
      [null, "none"],
      ["Pending", "pending"],
      ["Textbooks", "failed"],
      ["Quiet", "none"],
    ]);
  });

  it("keeps an unavailable library as a selectable tab without a book count", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        libraries: [
          rawLibrary({
            kb_id: "admin:kb:unavailable",
            name: "Temporarily closed",
            available: false,
            book_count: 0,
          }),
        ],
      }),
      { isAdmin: false },
    );

    expect(catalog.tabs().map((tab) => [tab.name, tab.count, tab.unavailable])).toEqual([
      [null, 0, false],
      ["Temporarily closed", 0, true],
    ]);
  });

  it("builds rows from the title, known authors and subject, without an edition", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [
          rawBook({
            book_id: "b1",
            title: "Fallback title",
            display_label: " ",
            authors: ["Zhang Ming", "Li Hua"],
            authors_et_al: true,
            subtitle: "3rd edition",
            edition: "3rd edition",
            discipline: "engineering",
          }),
          rawBook({
            book_id: "b2",
            kb_id: "user:kb:mine",
            kb_name: "Mine",
            kb_source: "user",
            title: "Linear Algebra",
            display_label: "Linear Algebra: An Introduction",
            authors: [],
            subtitle: "A first course",
            edition: null,
            year: 2020,
          }),
        ],
        libraries: [rawLibrary()],
      }),
      { isAdmin: false },
    );

    const allRows = catalog.rows({ allTab: true, etAlLabel: "et al." });
    expect(allRows[0].title).toBe("Fallback title");
    expect(allRows[0].authorsLabel).toBe("Zhang Ming, Li Hua et al.");
    expect(allRows[0].subject).toBe("engineering");
    expect(allRows[0].kbName).toBe("Textbooks");
    expect(allRows[0].status).toBeNull();
    expect(Object.keys(allRows[0])).not.toContain("editionOrYear");
    expect(Object.keys(allRows[0])).not.toContain("subtitle");
    expect(allRows[1].title).toBe("Linear Algebra: An Introduction");
    expect(allRows[1].authorsLabel).toBeNull();

    const ownRows = catalog.rows({ allTab: false });
    expect(ownRows[0].kbName).toBeNull();
  });

  it("treats unknown authors and an unknown subject as absent", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [
          rawBook({ book_id: "b1", authors: ["unknown"], discipline: "unknown" }),
          rawBook({ book_id: "b2", authors: ["Unknown"], discipline: "unknown" }),
          rawBook({ book_id: "b3", authors: [], discipline: "unknown" }),
        ],
        libraries: [rawLibrary()],
      }),
      { isAdmin: false },
    );

    const rows = catalog.rows({ allTab: false, etAlLabel: "et al." });
    for (const row of rows) {
      expect(row.authorsLabel).toBeNull();
      expect(row.subject).toBe("");
    }
  });

  it("drops placeholder authors while keeping real names", () => {
    const placeholders = [
      "unknown",
      "UNKNOWN",
      "未知",
      "佚名",
      "n/a",
      "N/A",
      "na",
      "none",
      "-",
      "—",
      "",
      "   ",
    ];
    const mixed = new BookAuthors({
      authors: [placeholders[0], "Zhang Ming", ...placeholders.slice(1), "Li Hua"],
      authorsEtAl: true,
    });
    expect(mixed.label("et al.")).toBe("Zhang Ming, Li Hua et al.");

    const allPlaceholders = new BookAuthors({
      authors: placeholders,
      authorsEtAl: true,
    });
    const noAuthors = new BookAuthors({ authors: [], authorsEtAl: true });
    expect(allPlaceholders.label("et al.")).toBeNull();
    expect(allPlaceholders.label("et al.")).toBe(noAuthors.label("et al."));
  });

  it("carries only an abnormal recognition status", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [
          rawBook({ book_id: "b1", ocr: { state: "done" } }),
          rawBook({ book_id: "b2", ocr: { state: "excluded" } }),
          rawBook({ book_id: "b3", ocr: { state: "failed" } }),
          rawBook({ book_id: "b4", ocr: { state: "partial" } }),
          rawBook({ book_id: "b5", ocr: { state: "queued" } }),
          rawBook({ book_id: "b6", ocr: { state: "running" } }),
        ],
        libraries: [rawLibrary()],
      }),
      { isAdmin: false },
    );

    const rows = catalog.rows({ allTab: false });
    expect(rows.map((row) => row.status?.state ?? null)).toEqual([
      null,
      null,
      "failed",
      "partial",
      "queued",
      "running",
    ]);
    expect(rows[4].status?.labelKey).toBe("Recognising");
    expect(rows[5].status?.labelKey).toBe("Recognising");
  });

  it("puts index markers in the book information model only", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [
          rawBook({ book_id: "b-normal", indexed: true }),
          rawBook({ book_id: "b-unindexed", indexed: false }),
          rawBook({
            book_id: "b-excluded",
            indexed: true,
            ocr: { state: "excluded" },
          }),
          rawBook({
            book_id: "b-both",
            indexed: false,
            ocr: { state: "excluded" },
          }),
          rawBook({ book_id: "b-unknown", indexed: null }),
        ],
        libraries: [rawLibrary()],
      }),
      { isAdmin: false },
    );

    expect(
      catalog.items.map(
        (book) => new BookBibliography(book, "Textbooks").markers,
      ),
    ).toEqual([
      [],
      ["Not indexed"],
      ["Excluded from search"],
      ["Not indexed", "Excluded from search"],
      [],
    ]);
  });

  it("keeps chemistry and drops facets with no books", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        disciplines: [
          { value: "math", count: 2 },
          { value: "chemistry", count: 1 },
          { value: "physics", count: 0 },
        ],
      }),
      { isAdmin: false },
    );

    expect(catalog.facets()).toEqual([
      { value: "math", count: 2 },
      { value: "chemistry", count: 1 },
    ]);
  });

  it("resolves a saved name to the user's library before a shared one", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        libraries: [
          rawLibrary({ kb_id: "admin:kb:notes", name: "Notes" }),
          rawLibrary({
            kb_id: "user:kb:notes",
            name: "Notes",
            source: "user",
            read_only: false,
          }),
        ],
      }),
      { isAdmin: false },
    );

    expect(catalog.resolveLegacy("Notes")?.kbId).toBe("user:kb:notes");
    expect(catalog.resolveLegacy("admin:kb:notes")?.kbId).toBe(
      "admin:kb:notes",
    );
    expect(catalog.resolveLegacy("gone")).toBeNull();
  });

  it("serialises only the filters the endpoint reads", () => {
    const params = new CatalogQuery({
      kbId: "admin:kb:textbooks",
      search: "  linear algebra ",
      discipline: "math",
      offset: 50,
      limit: 50,
    }).params();

    expect(params.get("kb")).toBe("admin:kb:textbooks");
    expect(params.get("q")).toBe("linear algebra");
    expect(params.get("discipline")).toBe("math");
    expect(params.get("offset")).toBe("50");
    expect(params.get("sort")).toBeNull();

    expect(new CatalogQuery({ search: "x" }).params().get("kb")).toBeNull();
  });

  it("reads the book digest the contract carries", () => {
    const digest = "c".repeat(64);
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 1,
        items: [rawBook({ sha256: digest })],
        libraries: [rawLibrary({ book_count: 1 })],
      }),
      { isAdmin: false },
    );

    expect(catalog.items[0].sha256).toBe(digest);
    // Only the library on screen is read for the queue.
    expect(
      catalog
        .ocrQueueLibraries("admin:kb:textbooks")
        .map((library) => library.kbId),
    ).toEqual(["admin:kb:textbooks"]);
  });

  it("reads a library only once its tab is shown", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        libraries: [
          rawLibrary({
            kb_id: "admin:kb:one",
            name: "One",
          }),
          rawLibrary({
            kb_id: "admin:kb:two",
            name: "Two",
          }),
          rawLibrary({
            kb_id: "admin:kb:three",
            name: "Three",
          }),
        ],
      }),
      { isAdmin: true },
    );

    expect(
      catalog.ocrQueueLibraries("admin:kb:one").map((library) => library.kbId),
    ).toEqual(["admin:kb:one"]);
    expect(catalog.ocrQueueLibraries(null)).toEqual([]);
    expect(
      catalog
        .ocrQueueLibraries("admin:kb:two", ["admin:kb:one"])
        .map((library) => library.kbId),
    ).toEqual(["admin:kb:two", "admin:kb:one"]);
  });

  it("keeps the library on screen when another library is shown too", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        libraries: [
          rawLibrary({
            kb_id: "user:kb:mine",
            name: "Mine",
            source: "user",
            read_only: false,
            book_count: 1,
          }),
          rawLibrary({
            kb_id: "admin:kb:batch",
            name: "Batch",
            book_count: 1,
          }),
        ],
      }),
      { isAdmin: false },
    );

    expect(
      catalog
        .ocrQueueLibraries("user:kb:mine")
        .map((library) => library.kbId),
    ).toEqual(["user:kb:mine"]);
    expect(
      catalog
        .ocrQueueLibraries(null, ["user:kb:mine"])
        .map((library) => library.kbId),
    ).toEqual(["user:kb:mine"]);
    expect(
      catalog
        .ocrQueueLibraries("user:kb:mine", ["admin:kb:batch"])
        .map((library) => library.kbId),
    ).toEqual(["user:kb:mine", "admin:kb:batch"]);
  });

  it("stamps the catalogue with the server clock from the response", async () => {
    const serverAt = 1_700_000_000_000;
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify(rawCatalog()), {
          status: 200,
          headers: { date: new Date(serverAt).toUTCString() },
        }),
      ),
    );

    const payload = await KnowledgeCatalogClient.list(new CatalogQuery({}));
    const catalog = KnowledgeCatalog.fromResponse(payload, { isAdmin: false });

    expect(payload.serverAt).toBe(serverAt);
    expect(catalog.snapshotAt).toBe(serverAt);
  });

  it("marks only a single-response page as complete", () => {
    const complete = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 1,
        items: [rawBook()],
        libraries: [rawLibrary({ book_count: 1 })],
      }),
      { isAdmin: false },
    );
    expect(complete.complete).toBe(true);

    const truncated = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 2,
        items: [rawBook()],
        libraries: [rawLibrary({ book_count: 2 })],
      }),
      { isAdmin: false },
    );
    expect(truncated.complete).toBe(false);

    const secondPage = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 2,
        offset: 1,
        items: [rawBook({ book_id: "book-2" })],
        libraries: [rawLibrary({ book_count: 2 })],
      }),
      { isAdmin: false },
    );
    const merged = truncated.appended(secondPage);
    expect(merged.items).toHaveLength(2);
    // Two pages read at different moments are not one complete snapshot.
    expect(merged.complete).toBe(false);
  });
});
