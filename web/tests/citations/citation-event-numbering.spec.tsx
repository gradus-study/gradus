// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it } from "vitest";
import { compactTracePreview } from "@/core/turn/trace-memory";
import { readerPageRoute } from "@/lib/learning-routes";
import { CitationResolver } from "@/lib/reader";
import { bookTarget, sourcesEvent } from "../helpers/citations";

describe("sources events", () => {
  it("resolves two tools' local [1] markers through their turn-global n", () => {
    // Each tool's text counted from one, so both calls wrote a local `[1]`.
    // The turn ledger rewrote them in listing order and put the same number
    // on the row, which is what the answer cites.
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([
        {
          n: 1,
          type: "rag",
          kb_name: "math kb",
          document_id: "doc-synthetic-source",
          page: 12,
          file_name: "source.pdf",
        },
      ]),
      sourcesEvent([
        {
          n: 2,
          type: "web",
          url: "https://example.com/paper",
          title: "Web paper",
        },
      ]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "web",
      href: "https://example.com/paper",
    });
  });

  it("resolves a legacy turn's markers against its final aggregated event", () => {
    // Turns recorded before the ledger carry no `n` on any row. Each event
    // numbered its own rows from one and the last complete list replaced the
    // earlier numbering, so the seed's [A, B] is superseded by the final
    // [A, B, C]: marker [3] names C, not the seed's first row.
    const rowA = { type: "web", url: "https://first.example/a", title: "A" };
    const rowB = { type: "web", url: "https://first.example/b", title: "B" };
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([rowA, rowB]),
      sourcesEvent([
        rowA,
        rowB,
        {
          type: "rag",
          kb_name: "math kb",
          document_id: "doc-synthetic-source",
          page: 12,
          file_name: "source.pdf",
        },
      ]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "web",
      href: "https://first.example/a",
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "web",
      href: "https://first.example/b",
    });
    expect(resolver.resolve("3")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
  });

  it("never slides a legacy marker onto the page of a dropped row", () => {
    // A legacy marker names a position in the reference list. Dropping only
    // the over-long middle row would put the third row at position two, so
    // marker [2] would open the wrong book page. The preview drops the whole
    // legacy group and lets the markers fall back.
    const oversized = `https://example.com/${"b".repeat(5_000)}`;
    const preview = compactTracePreview([
      sourcesEvent([
        { type: "web", url: "https://example.com/first", title: "first" },
        { type: "web", url: oversized, title: "middle" },
        {
          type: "rag",
          kb_name: "math kb",
          document_id: "doc-synthetic-source",
          page: 12,
          file_name: "source.pdf",
        },
      ]),
      { type: "done", stage: "", metadata: { status: "completed" } },
    ] as never);

    expect(preview.truncated).toBe(true);
    const resolver = CitationResolver.fromEvents(preview.events);
    expect(resolver.resolve("2")).toBeNull();
    expect(resolver.resolve("3")).toBeNull();
  });

  it("rejects a boolean n instead of reading it as number one", () => {
    // Python rejects booleans; `Number(true)` is 1 in JavaScript. Accepting
    // it made the boolean row claim the number the real `n: 1` row owns, so
    // that row vanished and the boolean row resolved in its place.
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([
        {
          n: true,
          type: "web",
          url: "https://example.com/bool",
          title: "bool",
        },
        { n: 1, type: "web", url: "https://example.com/one", title: "one" },
      ]),
    ] as never);

    // The boolean row is legacy: the numbered row owns one and the boolean
    // row follows at the next free position, as Python numbers them.
    expect(resolver.resolve("1")).toEqual({
      kind: "web",
      href: "https://example.com/one",
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "web",
      href: "https://example.com/bool",
    });
  });

  it("never lets an unnumbered row take a number a numbered row claims", () => {
    // A mixed turn: legacy rows arrive first without `n`, then the ledger's
    // rows claim one and two. The legacy rows fall back to positions three
    // and four instead of shadowing the numbered rows.
    const legacyRow = (page: number) => ({
      type: "rag",
      kb_name: "math kb",
      document_id: "doc-synthetic-source",
      page,
      file_name: "source.pdf",
    });
    const numberedRow = (n: number, page: number) => ({
      ...legacyRow(page),
      n,
    });
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([legacyRow(12), legacyRow(13)]),
      sourcesEvent([numberedRow(1, 20), numberedRow(2, 21)]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "20"),
      target: { ...bookTarget, pageId: "20", citedPageId: "20" },
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "21"),
      target: { ...bookTarget, pageId: "21", citedPageId: "21" },
    });
    expect(resolver.resolve("3")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("4")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "13"),
      target: { ...bookTarget, pageId: "13", citedPageId: "13" },
    });
  });

  it("numbers disjoint legacy events in emission order", () => {
    // The KB seed event and the loop's tool event carry disjoint rows. A
    // marker is a position in their concatenation, so [1] is the seed's
    // first row and [2] is the tool's first, not the last event's row one.
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([
        { type: "web", url: "https://first.example/a", title: "A" },
        { type: "web", url: "https://first.example/b", title: "B" },
      ]),
      sourcesEvent([
        {
          type: "rag",
          kb_name: "math kb",
          document_id: "doc-synthetic-source",
          page: 12,
          file_name: "source.pdf",
        },
      ]),
    ] as never);

    expect(resolver.resolve("1")).toEqual({
      kind: "web",
      href: "https://first.example/a",
    });
    expect(resolver.resolve("2")).toEqual({
      kind: "web",
      href: "https://first.example/b",
    });
    expect(resolver.resolve("3")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "12"),
      target: bookTarget,
    });
    expect(resolver.resolve("4")).toBeNull();
  });

  it("gives the KB seed and the loop's tool sources separate numbers", () => {
    // Shapes taken from the two emitters. The seed
    // (`deeptutor/agents/loop/pipeline.py`, `_retrieve_kb_seed_block`) forwards
    // rows from the `rag` tool's `_rag_sources`; the loop
    // (`deeptutor/agents/loop/agent_loop.py`, the final `stream.sources`)
    // emits `state.sources`, the tools it dispatched itself. The ledger
    // numbers the two events as one list, seed first, and the same number
    // rides on each row as `n`.
    const seedRow = (n: number, page: number) => ({
      n,
      type: "rag",
      kb_name: "math kb",
      file_name: "source.pdf",
          document_id: "doc-synthetic-source",
      title: "unit/source.pdf",
      content: `seeded passage on page ${page}`,
      source: "unit/source.pdf",
      page,
      chunk_id: `seed-${page}`,
      score: 0.9,
    });
    const toolRow = (n: number, page: number) => ({
      n,
      type: "rag",
      kb_name: "math kb",
      file_name: "source.pdf",
          document_id: "doc-synthetic-source",
      title: "unit/source.pdf",
      content: `retrieved passage on page ${page}`,
      source: "unit/source.pdf",
      page,
      chunk_id: `tool-${page}`,
      score: 0.8,
    });
    const resolver = CitationResolver.fromEvents([
      sourcesEvent([seedRow(1, 12), seedRow(2, 13)]),
      sourcesEvent([
        {
          n: 3,
          type: "web",
          url: "https://example.com/paper",
          title: "Web paper",
        },
        toolRow(4, 20),
      ]),
    ] as never);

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
      kind: "web",
      href: "https://example.com/paper",
    });
    expect(resolver.resolve("4")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "20"),
      target: { ...bookTarget, pageId: "20", citedPageId: "20" },
    });
  });

  it("numbers a recorded legacy turn in emission order", () => {
    // A legacy turn's `sources` events in `seq` order: the KB seed first
    // (`deeptutor/agents/loop/pipeline.py:1552-1583`), then the loop's
    // aggregated `state.sources` at the end
    // (`deeptutor/agents/loop/agent_loop.py:275-281`). The emitted rows carry
    // no `n`, so the markers name positions in the concatenation: the seed's
    // two rows first, then the web row and the tool's new page. The seed's
    // page-12 row repeated by the final event keeps its first position.
    const seedChunk = {
      type: "rag",
      kb_name: "math kb",
      document_id: "doc-synthetic-source",
      file_name: "source.pdf",
      page: 12,
      chunk_id: "unit/source.pdf:12:3",
      score: 0.91,
      content: "the seed's passage on page twelve",
    };
    const seedNeighbour = {
      ...seedChunk,
      page: 13,
      chunk_id: "unit/source.pdf:13:1",
      content: "the seed's passage on page thirteen",
    };
    const webRow = {
      type: "web",
      url: "https://example.com/paper",
      title: "Web paper",
    };
    const toolChunk = {
      ...seedChunk,
      page: 14,
      chunk_id: "unit/source.pdf:14:2",
      content: "a later rag call's passage",
    };
    const event = (seq: number, type: string, metadata: unknown = {}) => ({
      type,
      seq,
      turn_id: "turn-1",
      metadata,
    });

    const resolver = CitationResolver.fromEvents([
      event(1, "tool_call", { tool: "rag" }),
      // The seed event: one `rag` call per attached KB, rows in that order.
      event(2, "sources", { sources: [seedChunk, seedNeighbour] }),
      event(3, "tool_result", { tool: "search_material" }),
      event(4, "tool_result", { tool: "web_search" }),
      event(5, "tool_result", { tool: "rag" }),
      event(6, "content", { trace_kind: "llm_output" }),
      // `state.sources`: web_search's row, the chunk the rag call read again,
      // then its new passage — in dispatch order.
      event(7, "sources", { sources: [webRow, seedChunk, toolChunk] }),
      event(8, "done"),
    ] as never);

    // The seed event is the first half of the reference list, and the final
    // event appends only rows the seed did not carry.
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
      kind: "web",
      href: "https://example.com/paper",
    });
    expect(resolver.resolve("4")).toEqual({
      kind: "book",
      href: readerPageRoute(bookTarget.bookId, "14"),
      target: { ...bookTarget, pageId: "14", citedPageId: "14" },
    });
    expect(resolver.resolve("5")).toBeNull();
  });
});
