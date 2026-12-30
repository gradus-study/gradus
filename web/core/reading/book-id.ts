// MIT-licensed project file (not derived from DeepTutor sources).

import { decodeIdParts, encodeIdParts } from "./id-parts";

/**
 * The stable identity the reader route carries for one catalogue book.
 *
 * A catalogue row's `book_id` is derived by the backend from `(kb_id,
 * document_key)` and is only meaningful inside one catalogue response. The
 * reader needs an id that survives a refresh and can be pasted into a link, so
 * it encodes the two fields the source-page route actually addresses: the KB
 * name and the document key. The shape is deliberately short and URL-safe:
 *
 *     kb1.<base64url(kb_name)>.<base64url(document_key)>
 *
 * `document_key` may be a path; base64url avoids escaping differences between
 * Next's route segment encoding and the API's query encoding.
 *
 * A library another account granted is addressed by its full id instead of its
 * name: a bare name reaches only the caller's own and the public libraries.
 */
export interface ReaderBookRef {
  kbName: string;
  documentKey: string;
  documentId?: string;
}

const BOOK_ID_PREFIX = "kb1";
const ACCOUNT_LIBRARY = /^account:[^:]+:kb:/;
/** How a search answer names a library of the caller's account. */
const OWN_LIBRARY = /^account:kb:/;

/** How the reader names the library of one catalogue row. */
export function readerLibraryName(row: {
  kbId: string;
  kbName: string;
  kbSource: string;
}): string {
  // The catalogue marks the caller's own libraries "user" and all others "admin".
  const granted = row.kbSource === "admin" && ACCOUNT_LIBRARY.test(row.kbId);
  return granted ? row.kbId : row.kbName;
}

/**
 * The library of a citation, named as `readerLibraryName` names it, so that a
 * citation and the library page open the same tab.
 *
 * The bare name reaches the caller's own library before a public one. A search
 * answer writes a public library's full id when both have the name; it stays.
 */
export function citedLibraryName(reference: string): string {
  return reference.replace(OWN_LIBRARY, "");
}

/** The library that has a saved file, by its catalogue id, as `readerLibraryName` names it: the same
 *  book must not get a second id. It is the caller's own, or a public one that had the file already. */
export function savedLibraryName(kbId: string): string {
  return kbId.replace(/^.*?:kb:/, "");
}

export function encodeReaderBookId(
  kbName: string,
  documentKey: string,
  documentId?: string,
): string {
  const kb = kbName.trim();
  const document = documentKey.trim();
  if (!kb || !document) {
    throw new Error("A reader book needs a knowledge base and a document key");
  }
  const id = documentId?.trim();
  return encodeIdParts(BOOK_ID_PREFIX, id ? [kb, document, id] : [kb, document]);
}

export function decodeReaderBookId(bookId: string): ReaderBookRef | null {
  const parts =
    decodeIdParts(bookId, BOOK_ID_PREFIX, 3) ?? decodeIdParts(bookId, BOOK_ID_PREFIX, 2);
  if (!parts) return null;
  return parts.length === 3
    ? { kbName: parts[0], documentKey: parts[1], documentId: parts[2] }
    : { kbName: parts[0], documentKey: parts[1] };
}
