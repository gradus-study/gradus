// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/book-references.ts.

export interface BookReferencePayload {
  book_id: string;
  page_ids: string[];
}

export function normalizeBookReferences(
  value: unknown,
): BookReferencePayload[] {
  if (!Array.isArray(value)) return [];
  return value
    .map((item) => {
      const record: Record<string, unknown> =
        item && typeof item === "object"
          ? (item as Record<string, unknown>)
          : {};
      const bookId = typeof record.book_id === "string" ? record.book_id : "";
      const pageIds = Array.isArray(record.page_ids)
        ? record.page_ids.filter(
            (pageId): pageId is string =>
              typeof pageId === "string" && !!pageId,
          )
        : [];
      return bookId && pageIds.length
        ? { book_id: bookId, page_ids: Array.from(new Set(pageIds)) }
        : null;
    })
    .filter((item): item is BookReferencePayload => item !== null);
}
