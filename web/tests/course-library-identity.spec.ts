// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, expect, it, vi } from "vitest";
import { addCourseDraftSource, listReadableLibraryBooks } from "@/lib/course-api";
import { findCourseBook } from "@/lib/course-book-availability";
import { jsonResponse, stubFetch } from "./helpers/boundary";

afterEach(() => vi.unstubAllGlobals());

it("preserves duplicate ownership found on a later catalogue page for the picker to disable", async () => {
  stubFetch((request) => {
    if (request.pathname !== "/api/kb-catalog/books") return undefined;
    const offset = Number(request.searchParams.get("offset"));
    return jsonResponse({
      items: [{
        kb_id: offset ? "user:kb:destination" : "user:kb:original",
        kb_name: offset ? "destination" : "original",
        document_id: "doc-shared",
        title: "Synthetic duplicate",
      }],
      total: 2,
    });
  });
  expect((await listReadableLibraryBooks()).map(({ kb_id, document_id }) => ({ kb_id, document_id }))).toEqual([
    { kb_id: "user:kb:original", document_id: "doc-shared" },
    { kb_id: "user:kb:destination", document_id: "doc-shared" },
  ]);
});

it("preserves cross-library rows by library and document id, never by path or catalogue row id", async () => {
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
  expect(findCourseBook([book], { document_id: "doc-a" })).toBe(book);
  expect(findCourseBook([book], { document_id: "original/book.pdf" })).toBeUndefined();
  expect(findCourseBook([book], { document_id: "" })).toBeUndefined();
  const moved = { ...book, kb_name: "new-library" };
  expect(findCourseBook([moved], { document_id: "doc-a" })).toBe(moved);
  expect(findCourseBook([book, moved], { document_id: "doc-a" })).toBeUndefined();
});
