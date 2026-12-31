// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it } from "vitest";

import {
  KnowledgeCatalog,
  LibraryPermissions,
} from "@/features/ui-layout/tm/knowledge/catalog-model";

import { rawBook, rawCatalog, rawLibrary } from "./knowledge-fixtures";

function library(kind: "shared" | "own", available = true, readOnly?: boolean) {
  const catalog = KnowledgeCatalog.fromResponse(
    rawCatalog({
      libraries: [
        rawLibrary({
          kb_id: kind === "own" ? "user:kb:mine" : "admin:kb:textbooks",
          name: kind === "own" ? "Mine" : "Textbooks",
          source: kind === "own" ? "user" : "admin",
          read_only: readOnly ?? kind !== "own",
          available,
        }),
      ],
    }),
    { isAdmin: false },
  );
  return catalog.libraries[0];
}

describe("LibraryPermissions", () => {
  it("a student reading a shared library can only read", () => {
    const permissions = new LibraryPermissions(library("shared"), false);
    const book = KnowledgeCatalog.fromResponse(
      rawCatalog({ items: [rawBook()] }),
      { isAdmin: false },
    ).items[0];

    expect(permissions.canUpload).toBe(false);
    expect(permissions.canManageLibrary).toBe(false);
    expect(permissions.canDeleteLibrary).toBe(false);
    expect(permissions.canToggleVisibility).toBe(false);
    expect(permissions.canDeleteBook(book)).toBe(false);
  });

  it("a student can maintain their own library and delete a stored book", () => {
    const permissions = new LibraryPermissions(library("own"), false);
    const book = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [rawBook({ kb_id: "user:kb:mine", path: "raw/a.pdf" })],
      }),
      { isAdmin: false },
    ).items[0];

    expect(permissions.canUpload).toBe(true);
    expect(permissions.canManageLibrary).toBe(true);
    expect(permissions.canDeleteLibrary).toBe(true);
    expect(permissions.canDeleteBook(book)).toBe(true);
    expect(permissions.canToggleVisibility).toBe(false);
  });

  it("a student with write access to another account's library adds to it but cannot delete it", () => {
    const [shared] = KnowledgeCatalog.fromResponse(
      rawCatalog({
        libraries: [
          rawLibrary({
            kb_id: "account:u-2:kb:notes",
            name: "Notes",
            source: "admin",
            read_only: false,
            available: true,
          }),
        ],
      }),
      { isAdmin: false },
    ).libraries;

    expect(new LibraryPermissions(shared, false).canUpload).toBe(true);
    expect(new LibraryPermissions(shared, false).canDeleteLibrary).toBe(false);
    expect(new LibraryPermissions(shared, true).canDeleteLibrary).toBe(true);
    // Student visibility only exists for the administrators' own libraries.
    expect(new LibraryPermissions(shared, true).canToggleVisibility).toBe(false);
  });

  it("cannot delete a book that recognition has not stored yet", () => {
    const permissions = new LibraryPermissions(library("own"), false);
    const book = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [rawBook({ kb_id: "user:kb:mine", document_id: null, path: null })],
      }),
      { isAdmin: false },
    ).items[0];

    expect(permissions.canDeleteBook(book)).toBe(false);
  });

  it("an admin maintains every library but only toggles shared visibility", () => {
    const shared = new LibraryPermissions(library("shared", true, false), true);
    const own = new LibraryPermissions(library("own"), true);

    expect(shared.canUpload).toBe(true);
    expect(shared.canDeleteLibrary).toBe(true);
    expect(shared.canToggleVisibility).toBe(true);
    expect(own.canUpload).toBe(true);
    expect(own.canToggleVisibility).toBe(false);
  });

  it("hides every write action on a library the server cannot reach", () => {
    const permissions = new LibraryPermissions(library("own", false), true);

    expect(permissions.canUpload).toBe(false);
    expect(permissions.canManageLibrary).toBe(false);
    expect(permissions.canDeleteLibrary).toBe(false);
    expect(permissions.canToggleVisibility).toBe(false);
  });

  it("offers the reader for a recognised stored book, even when its page count is unknown", () => {
    const permissions = new LibraryPermissions(library("shared"), false);
    const readable = KnowledgeCatalog.fromResponse(
      rawCatalog({
        items: [
          rawBook({ book_id: "ok" }),
          rawBook({
            book_id: "failed",
            ocr: { state: "failed" },
          }),
          rawBook({
            book_id: "excluded",
            ocr: { state: "excluded" },
          }),
          rawBook({
            book_id: "unstored",
            document_id: null,
            path: null,
          }),
          rawBook({
            book_id: "empty",
            page_count: 0,
          }),
          rawBook({
            // The stock pipeline never recorded a count; the reader derives it.
            book_id: "stock",
            page_count: null,
            ocr: { state: "done" },
          }),
          rawBook({
            book_id: "queued",
            page_count: null,
            ocr: { state: "queued" },
          }),
          rawBook({
            book_id: "running",
            page_count: null,
            ocr: { state: "running" },
          }),
          rawBook({
            book_id: "failed-unknown-pages",
            page_count: null,
            ocr: { state: "failed" },
          }),
        ],
      }),
      { isAdmin: false },
    ).items;
    const byId = new Map(readable.map((book) => [book.bookId, book]));

    expect(permissions.canReadBook(byId.get("ok")!)).toBe(true);
    expect(permissions.readerBookId(byId.get("ok")!)).toMatch(/^kb2\./);
    expect(permissions.canReadBook(byId.get("failed")!)).toBe(false);
    // "Excluded" only keeps the book out of retrieval; its pages still read.
    expect(permissions.canReadBook(byId.get("excluded")!)).toBe(true);
    expect(permissions.canReadBook(byId.get("unstored")!)).toBe(false);
    expect(permissions.canReadBook(byId.get("empty")!)).toBe(false);
    expect(permissions.canReadBook(byId.get("stock")!)).toBe(true);
    expect(permissions.readerBookId(byId.get("stock")!)).toMatch(/^kb2\./);
    expect(permissions.canReadBook(byId.get("queued")!)).toBe(false);
    expect(permissions.canReadBook(byId.get("running")!)).toBe(false);
    expect(permissions.canReadBook(byId.get("failed-unknown-pages")!)).toBe(false);
    expect(permissions.readerBookId(byId.get("failed")!)).toBeNull();
  });
});
