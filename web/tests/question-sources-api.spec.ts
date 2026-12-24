import { afterEach, describe, expect, it, vi } from "vitest";

import {
  QuestionSourceError,
  createSource,
  getItemPreview,
  listLibraryBooks,
  listSourceItems,
} from "@/lib/question-sources-api";
import { emptySourceInput } from "@/lib/question-sources";

function stubFetch(status: number, body: unknown) {
  const fetchMock = vi.fn(async () => new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

describe("question source admin client", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends the source fields with a create request", async () => {
    const fetchMock = stubFetch(201, { source: { source_id: "synth-a" } });
    await createSource({ ...emptySourceInput(), name: "SYNTH x" });
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toContain("/api/question-bank/sources");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toMatchObject({ name: "SYNTH x" });
    expect(JSON.parse(init.body as string)).not.toHaveProperty("confirm_license");
  });

  it("reports a 403 for a non-administrator as forbidden", async () => {
    stubFetch(403, { detail: "Admin access required" });
    const error = (await listSourceItems("synth-a").catch((e) => e)) as QuestionSourceError;
    expect(error.code).toBe("forbidden");
  });

  it("pages and filters the item list through the query string", async () => {
    const fetchMock = stubFetch(200, { items: [], total: 0, limit: 10, offset: 20 });
    await listSourceItems("synth/a", { chapterKey: "ch01", limit: 10, offset: 20 });
    const [url] = fetchMock.mock.calls[0] as unknown as [string];
    expect(url).toContain("/sources/synth%2Fa/items?");
    expect(url).toContain("chapter_key=ch01");
    expect(url).toContain("limit=10");
    expect(url).toContain("offset=20");
  });

  it("fetches a solution only through the item preview route", async () => {
    const fetchMock = stubFetch(200, { item: {}, solutions: [] });
    await getItemPreview("item-1");
    const [url] = fetchMock.mock.calls[0] as unknown as [string];
    expect(url).toMatch(/\/api\/question-bank\/items\/item-1(\?|$)/);
  });

  it("reads library books with authors and authors_et_al from /api/question-bank/books", async () => {
    const fetchMock = stubFetch(200, {
      books: [
        {
          kb_name: "synth-kb",
          document_key: "a.pdf",
          title: "SYNTH Algebra",
          edition: "4",
          authors: ["Alice Smith", "Bob Jones"],
          authors_et_al: true,
          page_count: 300,
        },
      ],
    });
    const books = await listLibraryBooks();
    const [url] = fetchMock.mock.calls[0] as unknown as [string];
    expect(url).toContain("/api/question-bank/books");
    expect(books).toEqual([
      {
        kb_name: "synth-kb",
        document_key: "a.pdf",
        title: "SYNTH Algebra",
        edition: "4",
        authors: ["Alice Smith", "Bob Jones"],
        authors_et_al: true,
        page_count: 300,
      },
    ]);
  });
});
