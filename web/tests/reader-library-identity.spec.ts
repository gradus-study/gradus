// MIT-licensed project file (not derived from DeepTutor sources).
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  KnowledgeCatalog,
  LibraryPermissions,
} from "@/features/ui-layout/tm/knowledge/catalog-model";
import { decodeReaderBookId, encodeReaderBookId } from "@/core/reading/book-id";
import { CitationResolver } from "@/core/answer/citation-targets";
import { ExistingApiReaderDataSource } from "@/core/reading/library-book";

import { rawBook, rawCatalog } from "./knowledge-fixtures";

const { apiFetch } = vi.hoisted(() => ({ apiFetch: vi.fn() }));
vi.mock("@/core/http/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/core/http/client")>()),
  apiFetch,
}));

const GRANTED = "account:u-2:kb:Notes";
const KEY = "unit/a.pdf";

function row(kbId: string, kbName: string, kbSource: "admin" | "user", title: string) {
  return rawBook({
    book_id: kbId,
    kb_id: kbId,
    kb_name: kbName,
    kb_source: kbSource,
    document_id: `doc-${title.toLowerCase().replace(/\s+/g, "-")}`,
    path: KEY,
    title,
    display_label: title,
  });
}

// The other libraries of that name come first, so a lookup by name alone would stop there.
const rows = [
  row(GRANTED, "Notes", "admin", "Granted"),
  row("admin:kb:Notes", "Notes", "admin", "Public notes"),
  row("account:u-1:kb:Notes", "Notes", "user", "Mine"),
  row("admin:kb:Textbooks", "Textbooks", "admin", "Public"),
];

function readerId(title: string): string {
  const { items } = KnowledgeCatalog.fromResponse(rawCatalog({ items: rows }), {
    isAdmin: false,
  });
  const book = items.find((item) => item.title === title)!;
  return new LibraryPermissions(null, false).readerBookId(book)!;
}

function citedBookId(kbName: string): string {
  const title =
    kbName === GRANTED || kbName === "admin:kb:Notes"
      ? kbName === GRANTED ? "Granted" : "Public notes"
      : kbName === "admin:kb:Textbooks" || kbName === "Textbooks"
        ? "Public"
        : "Mine";
  const source = {
    type: "rag",
    n: 1,
    kb_name: kbName,
    document_id: `doc-${title.toLowerCase().replace(/\s+/g, "-")}`,
    page: 2,
  };
  const targets = CitationResolver.fromEvents([
    { type: "sources", metadata: { sources: [source] } },
  ] as never).bookTargets();
  return targets.get("1")!.bookId;
}

async function opened(bookId: string) {
  const reader = new ExistingApiReaderDataSource();
  const [book, page] = await Promise.all([
    reader.getBook(bookId),
    reader.getPage(bookId, "2"),
  ]);
  return { title: book.title, image: page.imageUrl ?? "" };
}

describe("a granted library beside an own library of the same name", () => {
  beforeEach(() => {
    apiFetch.mockImplementation(async () =>
      Response.json({ items: rows, total: rows.length }),
    );
  });

  it("opens the granted book by its library id", async () => {
    const id = readerId("Granted");
    expect(decodeReaderBookId(id)).toEqual({
      kbName: GRANTED,
      documentKey: KEY,
      documentId: "doc-granted",
    });
    const { title, image } = await opened(id);
    expect(title).toBe("Granted");
    expect(image).toContain(`/${encodeURIComponent(GRANTED)}/source-page?`);
  });

  it.each([
    ["Mine", "Notes"],
    ["Public", "Textbooks"],
  ])("keeps the bare name of the library that holds %s", async (title, name) => {
    const id = readerId(title);
    const documentId = `doc-${title.toLowerCase().replace(/\s+/g, "-")}`;
    expect(id).toBe(encodeReaderBookId(name, KEY, documentId));
    const book = await opened(id);
    expect(book.title).toBe(title);
    expect(book.image).toContain(`/${name}/source-page?`);
  });

  it.each([
    [GRANTED, "Granted"],
    ["Notes", "Mine"],
    ["admin:kb:Textbooks", "Public"],
    ["Textbooks", "Public"],
    // The two forms a search answer uses when both libraries have the name.
    ["account:kb:Notes", "Mine"],
    ["admin:kb:Notes", "Public notes"],
  ])("a citation of %s opens %s", async (kbName, title) => {
    expect((await opened(citedBookId(kbName))).title).toBe(title);
  });

  it("opens the cited own document by its stable document id", () => {
    expect(decodeReaderBookId(citedBookId("account:kb:Notes"))).toEqual({
      kbName: "Notes",
      documentKey: "doc-mine",
      documentId: "doc-mine",
    });
  });

  it("asks the server for the cited library", async () => {
    const own = await opened(citedBookId("account:kb:Notes"));
    const shared = await opened(citedBookId("admin:kb:Notes"));
    // The server looks a bare name up among the caller's own libraries first.
    expect(own.image).toContain("/Notes/source-page?");
    expect(shared.image).toContain(
      `/${encodeURIComponent("admin:kb:Notes")}/source-page?`,
    );
  });
});

describe("asking whether a book is gone", () => {
  it("opens the book in a browser without AbortSignal.timeout", async () => {
    apiFetch.mockImplementation(async () =>
      Response.json({ items: rows, total: rows.length }),
    );
    // Safari before 16 does not have it.
    const timeout = Object.getOwnPropertyDescriptor(AbortSignal, "timeout")!;
    Reflect.deleteProperty(AbortSignal, "timeout");
    try {
      expect((await opened(readerId("Mine"))).title).toBe("Mine");
    } finally {
      Object.defineProperty(AbortSignal, "timeout", timeout);
    }
  });
});
