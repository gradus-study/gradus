// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it } from "vitest";
import { compactTracePreview } from "@/core/turn/trace-memory";
import { readerPageRoute } from "@/lib/learning-routes";
import { CitationResolver } from "@/lib/reader";
import { bookTarget, sourcesEvent } from "../helpers/citations";

describe("sources events", () => {
  it("keeps the seed rows when a legacy tool event is disjoint", () => {
    // A TypeScript-native turn emits no `n`: the KB seed event carries the
    // rows the model read before the loop, and the loop's final event carries
    // only the tools it dispatched. The answer's [1] and [2] name the seed's
    // rows; the tool's row follows as [3].
    const seedChunk = (page: number) => ({
      type: "rag",
      kb_name: "math kb",
      file_name: "source.pdf",
      document_id: "doc-synthetic-source",
      title: "unit/source.pdf",
      content: `seeded passage on page ${page}`,
      source: "unit/source.pdf",
      page,
      chunk_id: `unit/source.pdf:${page}:1`,
      score: 0.9,
    });
    const toolChunk = {
      type: "rag",
      kb_name: "math kb",
      file_name: "source.pdf",
      document_id: "doc-synthetic-source",
      title: "unit/source.pdf",
      content: "a later rag call's passage",
      source: "unit/source.pdf",
      page: 20,
      chunk_id: "unit/source.pdf:20:2",
      score: 0.8,
    };
    const events = [
      {
        type: "sources",
        seq: 2,
        turn_id: "turn-1",
        metadata: { sources: [seedChunk(12), seedChunk(13)] },
      },
      {
        type: "sources",
        seq: 7,
        turn_id: "turn-1",
        // The same seed chunk retrieved again: a re-read keeps its chunk id
        // while its score changes, so it is the same position, not a new one.
        metadata: {
          sources: [{ ...seedChunk(12), score: 0.4 }, toolChunk],
        },
      },
    ] as never;

    const resolver = CitationResolver.fromEvents(events);
    expect(resolver.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "13"),
      target: { ...bookTarget, pageId: "13", citedPageId: "13" },
    });
    expect(resolver.resolve("3")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "20"),
      target: { ...bookTarget, pageId: "20", citedPageId: "20" },
    });

    // The settled preview must keep both events' rows, or a reopened answer
    // resolves [1] and [2] against a list that starts at the tool's row.
    const preview = compactTracePreview([
      ...events,
      { type: "done", seq: 8, turn_id: "turn-1", metadata: {} },
    ] as never);
    expect(preview.truncated).toBe(false);
    const previewResolver = CitationResolver.fromEvents(preview.events);
    for (const key of ["1", "2", "3"]) {
      expect(previewResolver.resolve(key)).toEqual(resolver.resolve(key));
    }
  });

  it("drops an event the stream delivered twice", () => {
    // The chat reducer rejects a re-delivered frame by `turn_id` + `seq`
    // (`web/core/turn/conversation-reducer.ts`); the resolver keeps
    // the same rule so its numbering also survives a hand-built events array.
    // The re-delivered seed frame arrives after the later event; its row is
    // the same position, not a third one.
    const seedA = {
      type: "web",
      url: "https://first.example/a",
      title: "A",
    };
    const seedB = {
      type: "web",
      url: "https://first.example/b",
      title: "B",
    };
    const seedEvent = {
      type: "sources",
      seq: 2,
      turn_id: "turn-1",
      metadata: { sources: [seedA] },
    };
    const resolver = CitationResolver.fromEvents([
      seedEvent,
      {
        type: "sources",
        seq: 7,
        turn_id: "turn-1",
        metadata: { sources: [seedB] },
      },
      seedEvent,
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "web",
      href: "https://first.example/a",
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "web",
      href: "https://first.example/b",
    });
    expect(resolver.resolve("3")).toBeNull();
  });

  it("ignores a final event that repeats earlier rows with the same n", () => {
    // A later aggregate can re-list rows the earlier events carried. The
    // ledger's number is the row's identity, so the repeat adds no entry and
    // every marker still names the same source.
    const book = (n: number, page: number) => ({
      n,
      type: "rag",
      kb_name: "math kb",
      document_id: "doc-synthetic-source",
      page,
      file_name: "source.pdf",
    });
    const web = {
      n: 3,
      type: "web",
      url: "https://example.com/paper",
      title: "Web paper",
    };
    const events = [
      sourcesEvent([book(1, 12), book(2, 13)]),
      sourcesEvent([web]),
    ];
    const withoutRepeat = CitationResolver.fromEvents(events as never);
    const withRepeat = CitationResolver.fromEvents([
      ...events,
      sourcesEvent([book(1, 12), book(2, 13), web]),
    ] as never);

    for (const key of ["1", "2", "3", "4", "5"]) {
      expect(withRepeat.resolve(key)).toEqual(withoutRepeat.resolve(key));
    }
    expect(withRepeat.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(withRepeat.resolve("3")).toEqual({
      kind: "web",
      href: "https://example.com/paper",
    });
    expect(withRepeat.resolve("4")).toBeNull();
  });

  it("keeps the legacy numbering when the last event repeats the whole list", () => {
    // Before turn-global numbering every event was numbered from one and the
    // later, complete list replaced the earlier numbering
    // (origin/dev:web/lib/reader/citation-targets.ts, `citationTargetsFromEvents`).
    // A final aggregate that repeats every earlier row still resolves to
    // those entries.
    const rows = [
      {
        type: "rag",
        kb_name: "math kb",
        document_id: "doc-synthetic-source",
        page: 12,
        file_name: "source.pdf",
      },
      { type: "web", url: "https://example.com/paper", title: "Web paper" },
      {
        type: "rag",
        kb_name: "math kb",
        document_id: "doc-synthetic-source",
        page: 13,
        file_name: "source.pdf",
      },
    ];
    const once = CitationResolver.fromEvents([sourcesEvent(rows)] as never);
    const repeated = CitationResolver.fromEvents([
      sourcesEvent(rows),
      sourcesEvent(rows),
    ] as never);

    for (const key of ["1", "2", "3"]) {
      expect(repeated.resolve(key)).toEqual(once.resolve(key));
    }
    expect(repeated.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(repeated.resolve("2")).toEqual({
      kind: "web",
      href: "https://example.com/paper",
    });
    expect(repeated.resolve("3")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "13"),
      target: { ...bookTarget, pageId: "13", citedPageId: "13" },
    });
  });

  it("numbers two chunks on one page without collapsing them", () => {
    // `fulltext_index` emits one row per chunk, not per page: both rows below name
    // page 12 and have no chunk id, so they hold numbers one and two and the
    // web row lands on three.
    const chunk = (blockId: string) => ({
      type: "rag",
      kb_name: "math kb",
      document_id: "doc-synthetic-source",
      page: 12,
      file_name: "source.pdf",
      block_ids: [blockId],
      snippet: `passage from ${blockId}`,
    });
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([
        chunk("block-1"),
        chunk("block-2"),
        { type: "web", url: "https://example.com/paper", title: "Web paper" },
      ]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("3")).toEqual({
      kind: "web",
      href: "https://example.com/paper",
    });
    expect(resolver.resolve("4")).toBeNull();
  });

  it("resolves every prefix the display layer accepts", () => {
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([
        {
          type: "rag",
          kb_name: "math kb",
          document_id: "doc-synthetic-source",
          page: 12,
          file_name: "source.pdf",
        },
        { type: "web", url: "https://example.com/paper", title: "Web paper" },
      ]),
    ] as never);

    const book = {
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    };
    const web = { kind: "web", href: "https://example.com/paper" };
    for (const key of ["1", "src-1", "rag-1", "code-1"]) {
      expect(resolver.resolve(key)).toEqual(book);
    }
    for (const key of ["2", "src-2", "web-2", "code-2"]) {
      expect(resolver.resolve(key)).toEqual(web);
    }
  });

  it("keeps the earlier rows when a later event is empty", () => {
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([
        { type: "web", url: "https://first.example/a", title: "A" },
      ]),
      sourcesEvent([]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "web",
      href: "https://first.example/a",
    });
  });
});
