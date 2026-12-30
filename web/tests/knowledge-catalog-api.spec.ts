// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, expect, it, vi } from "vitest";

import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";

afterEach(() => vi.unstubAllGlobals());

it.each([true, false])("asks about a document id and returns presence %s", async (present) => {
  const fetch = vi.fn(async (_input: RequestInfo | URL) =>
    Response.json({ document_id: "doc-synthetic", present }),
  );
  vi.stubGlobal("fetch", fetch);

  const result = await KnowledgeCatalogClient.bookPresence("user:kb:notes", "doc-synthetic");

  expect(result).toEqual({ documentId: "doc-synthetic", present });
  const [input] = fetch.mock.calls[0];
  const url = new URL(String(input), "http://localhost");
  expect(url.pathname).toBe("/api/kb-catalog/book");
  expect([...url.searchParams]).toEqual([
    ["kb", "user:kb:notes"],
    ["document_id", "doc-synthetic"],
    ["dt_workspace", ""],
  ]);
});

it.each([{}, { document_id: "" }, { document_id: 42 }, { book_id: "old-id" }])(
  "does not treat an answer without a document id as a presence result: %j",
  async (payload) => {
    vi.stubGlobal("fetch", vi.fn(async () => Response.json({ ...payload, present: true })));
    expect(await KnowledgeCatalogClient.bookPresence("user:kb:notes", "doc-synthetic")).toBeNull();
  },
);

it("does not confuse an unavailable lookup with an absent document", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 503 })));
  expect(await KnowledgeCatalogClient.bookPresence("user:kb:notes", "doc-synthetic")).toBeNull();
});
