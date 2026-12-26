// MIT-licensed project file (not derived from DeepTutor sources).
// Book citations saved with a conversation are cleaned before the reader uses them.
import assert from "node:assert/strict";
import { test } from "node:test";

import { normalizeBookReferences } from "../../core/turn/book-references";

test("a saved book citation keeps valid pages once and drops incomplete rows", () => {
  assert.deepEqual(
    normalizeBookReferences([
      { book_id: "book/一", page_ids: ["p1", "p1", "", 2, "p2"] },
      { book_id: "no-pages", page_ids: [] },
      { book_id: "", page_ids: ["p3"] },
      null,
    ]),
    [{ book_id: "book/一", page_ids: ["p1", "p2"] }],
  );
});

test("a missing or malformed saved citation list opens as no citations", () => {
  assert.deepEqual(normalizeBookReferences(undefined), []);
  assert.deepEqual(normalizeBookReferences({ book_id: "book", page_ids: ["p1"] }), []);
});
