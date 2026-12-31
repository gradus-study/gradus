// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, expect, it, vi } from "vitest";
import { addCourseDraftSource, listReadableLibraryBooks } from "@/lib/course-api";
import { findCourseBook } from "@/lib/course-book-availability";
import { jsonResponse, stubFetch } from "./helpers/boundary";

afterEach(() => vi.unstubAllGlobals());

it("deduplicates by library and document id, never by path or catalogue row id", async () => {
  const row = {
    book_id: "row-old",
    kb_id: "user:kb:synthetic",
    kb_name: "synthetic",
    title: "Synthetic book",
    path: "original/book.pdf",
    document_id: "doc-a",
  };
  stubFetch((request) =>
    request.pathname === "/api/kb-catalog/books"
      ? jsonResponse({
        items: [
          row,
          { ...row, book_id: "row-renamed", path: "moved/renamed.pdf" },
          { ...row, document_id: "doc-b" },
          { ...row, kb_id: "admin:kb:synthetic" },
          { ...row, book_id: "upload-a", document_id: null },
          { ...row, book_id: "upload-b", document_id: null },
        ],
        total: 6,
      })
      : undefined,
  );
  const books = await listReadableLibraryBooks();
  expect(books.map(({ kb_id, document_id, path, status }) => ({ kb_id, document_id, path, status }))).toEqual([
    { kb_id: "user:kb:synthetic", document_id: "doc-a", path: "original/book.pdf", status: undefined },
    { kb_id: "user:kb:synthetic", document_id: "doc-b", path: "original/book.pdf", status: undefined },
    { kb_id: "admin:kb:synthetic", document_id: "doc-a", path: "original/book.pdf", status: undefined },
    { kb_id: "user:kb:synthetic", document_id: "", path: "original/book.pdf", status: "Processing" },
    { kb_id: "user:kb:synthetic", document_id: "", path: "original/book.pdf", status: "Processing" },
  ]);
});

it("sends the published document-id request when attaching a draft book", async () => {
  const { calls } = stubFetch((request) =>
    request.pathname === "/api/mastery-paths/topics/draft-synthetic/draft/sources"
      ? jsonResponse({ path_id: "draft-synthetic", path_revision: 7 })
      : undefined,
  );
  const result = await addCourseDraftSource("draft-synthetic", {
    kb_id: "user:kb:synthetic",
    document_id: "doc-authoritative",
    title: "Renamed book",
  });
  expect(result.path_revision).toBe(7);
  expect(calls).toHaveLength(1);
  expect(calls[0].method).toBe("POST");
  expect(calls[0].json()).toEqual({
    kb_id: "user:kb:synthetic",
    document_id: "doc-authoritative",
    title: "Renamed book",
  });
});

it("does not match a course book by its former path or an empty id", () => {
  const book = { kb_name: "synthetic", document_id: "doc-a", unresolved: false, available: true };
  expect(findCourseBook([book], { kb_name: "synthetic", document_id: "doc-a" })).toBe(book);
  expect(findCourseBook([book], { kb_name: "synthetic", document_id: "original/book.pdf" })).toBeUndefined();
  expect(findCourseBook([book], { kb_name: "other", document_id: "doc-a" })).toBeUndefined();
  expect(findCourseBook([book], { kb_name: "synthetic", document_id: "" })).toBeUndefined();
});
