// MIT-licensed project file (not derived from DeepTutor sources).
/** Reads the server's catalogue of the books an account can open. */
import type { components } from "@/contracts/generated/api";
import { apiUrl } from "../http/client";
import { fetchList } from "../http/try-again";
import { isNoAuthor } from "../reading/author-names";
import { encodeReaderBookId } from "../reading/book-id";
import { catalogRecord } from "../reading/library-book";
import { expectJson } from "../turn/conversation-server";

export interface Book {
  id: string;
  title: string;
  authors: string[];
  /** Null while nobody knows it. */
  pageCount: number | null;
  /** From the student's own library, not from a shared one. */
  isMine: boolean;
  /** How far the text of the pages has been read out. The book can be opened in any case. */
  reading: "ready" | "recognizing" | "failed";
}

/** A row of the catalogue. */
export interface Row {
  id: string;
  library: string;
  /** Null: it cannot be opened, because the file is not in the library yet or was left out. */
  book: Book | null;
  /** The file is still being taken into the library. */
  isComing: boolean;
}
export interface Part {
  rows: Row[];
  /** Of all rows, also those that are not in this part. */
  total: number;
  /** The libraries of which the server could not say what is in them. */
  unread: { id: string; name: string }[];
}

type Schemas = components["schemas"];

function bookOf(row: Schemas["CatalogBookModel"]): Book | null {
  const record = row.document_id && row.ocr.state !== "excluded" ? catalogRecord(row) : null;
  if (!record) return null;
  const { kbName, documentKey, documentId, title, authors, pageCount, isRecognizing } = record;
  return {
    id: encodeReaderBookId(kbName, documentKey, documentId ?? undefined),
    // A document without a title of its own is named by its path in the library.
    title: title === documentKey ? documentKey.split("/").pop()! : title,
    authors: authors.filter((name) => !isNoAuthor(name)),
    pageCount,
    isMine: row.kb_source === "user",
    reading: isRecognizing ? "recognizing" : row.ocr.state === "failed" ? "failed" : "ready",
  };
}

/** `words` look for books; without them these are all, one library after the other. */
export async function readCatalogue(
  { words, offset = 0, limit }: { words?: string; offset?: number; limit: number }, signal: AbortSignal,
): Promise<Part> {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit), ...words && { q: words } });
  const { items, total, libraries } = await expectJson<Schemas["CatalogResponse"]>(
    await fetchList(apiUrl(`/api/kb-catalog/books?${query}`), { cache: "no-store", signal }),
  );
  signal.throwIfAborted();
  // Without this an answer of another kind would look like a shelf without books.
  if (!Array.isArray(items) || !Array.isArray(libraries)) throw new Error("Not a catalogue");
  return {
    rows: items.map((row) => ({
      id: row.book_id, library: row.kb_id, book: bookOf(row),
      isComing: !row.document_id && (row.ocr.state === "queued" || row.ocr.state === "running"),
    })),
    total,
    unread: libraries.filter(({ available }) => available === false).map(({ kb_id: id, name }) => ({ id, name })),
  };
}
