// MIT-licensed project file (not derived from DeepTutor sources).

import { decodeIdParts, encodeIdParts } from './id-parts'

/**
 * The stable identity the reader route carries for one catalogue book.
 *
 * Only the library reference and persistent document id name a book.
 * Display paths are deliberately absent, so renaming a file keeps its route,
 * open tab, page cache and reading position unchanged.
 *
 * A library another account granted is addressed by its full id instead of its
 * name: a bare name reaches only the caller's own and the public libraries.
 */
export interface ReaderBookRef {
  kbName: string
  documentId: string
}

const BOOK_ID_PREFIX = 'kb2'
const ACCOUNT_LIBRARY = /^account:[^:]+:kb:/
/** How a search answer names a library of the caller's account. */
const OWN_LIBRARY = /^account:kb:/

/** How the reader names the library of one catalogue row. */
export function readerLibraryName(row: { kbId: string; kbName: string; kbSource: string }): string {
  // The catalogue marks the caller's own libraries "user" and all others "admin".
  const granted = row.kbSource === 'admin' && ACCOUNT_LIBRARY.test(row.kbId)
  return granted ? row.kbId : row.kbName
}

/**
 * The library of a citation, named as `readerLibraryName` names it, so that a
 * citation and the library page open the same tab.
 *
 * The bare name reaches the caller's own library before a public one. A search
 * answer writes a public library's full id when both have the name; it stays.
 */
export function citedLibraryName(reference: string): string {
  return reference.replace(OWN_LIBRARY, '')
}

/** The library that has a saved file, by its catalogue id, as `readerLibraryName` names it: the same
 *  book must not get a second id. It is the caller's own, or a public one that had the file already. */
export function savedLibraryName(kbId: string): string {
  return kbId.replace(/^.*?:kb:/, '')
}

export function encodeReaderBookId(kbName: string, documentId: string): string {
  const kb = kbName.trim()
  const document = documentId.trim()
  if (!kb || !document) {
    throw new Error('A reader book needs a knowledge base and a document id')
  }
  return encodeIdParts(BOOK_ID_PREFIX, [kb, document])
}

export function decodeReaderBookId(bookId: string): ReaderBookRef | null {
  const parts = decodeIdParts(bookId, BOOK_ID_PREFIX, 2)
  if (!parts) return null
  return { kbName: parts[0], documentId: parts[1] }
}
