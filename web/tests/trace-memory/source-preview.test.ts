// Modified by the Gradus project, 2026.
// Covers citation row identity, limits, and source ordering in previews.
import assert from "node:assert/strict";
import test from "node:test";

import type { StreamEvent } from "../../features/chat/model/protocol";
import { compactTracePreview } from "../../features/chat/trace/memory";
import { event } from "../helpers/trace-memory-support";

test("a preview caps and dedupes long source rows inside its byte budget", () => {
  const rows: Array<Record<string, unknown>> = Array.from(
    { length: 300 },
    (_, index) => ({
      n: index + 1,
      type: "rag",
      kb_name: "math kb",
      document_key: `unit/${index + 1}/${"d".repeat(400)}`,
      page: index + 1,
      title: "t".repeat(400),
      content: "passage ".repeat(1_000),
      score: 0.9,
    }),
  );
  // A later row repeats number 1; the first row owns the number.
  rows.unshift({
    n: 1,
    type: "web",
    url: "https://example.com/first",
    content: "repeated row",
  });

  const preview = compactTracePreview(
    [
      {
        ...event("sources", "", { sources: rows }),
        seq: 1,
        turn_id: "turn-1",
      },
      { ...event("done", "", { status: "completed" }), seq: 2 },
    ],
    200,
    1024,
  );

  assert.equal(preview.truncated, true);
  assert.ok(
    new TextEncoder().encode(JSON.stringify(preview.events)).length <= 1024,
  );
  const sources = preview.events.filter((item) => item.type === "sources");
  assert.equal(sources.length, 1);
  const kept = (sources[0].metadata as { sources: Array<Record<string, unknown>> })
    .sources;
  assert.ok(kept.length > 0 && kept.length < 200);
  assert.equal(kept[0].n, 1);
  assert.equal(kept[0].url, "https://example.com/first");
  assert.equal("content" in kept[0], false);
  assert.ok(
    kept.every((row) => !("content" in row) && !("score" in row)),
  );
  assert.ok(
    kept.every(
      (row) => typeof row.title !== "string" || row.title.length <= 120,
    ),
  );
});

test("a preview never cuts a URL or document locator", () => {
  const intact = `https://example.com/${"a".repeat(612)}`;
  const oversized = `https://example.com/${"b".repeat(5_000)}`;

  const preview = compactTracePreview([
    {
      ...event("sources", "", {
        sources: [
          {
            n: 1,
            type: "web",
            url: intact,
            title: "a title ".repeat(100),
            content: "passage",
          },
          {
            n: 2,
            type: "web",
            url: oversized,
            title: "oversized",
          },
        ],
      }),
      seq: 1,
      turn_id: "turn-1",
    },
    { ...event("done", "", { status: "completed" }), seq: 2 },
  ]);

  const sources = preview.events.filter((item) => item.type === "sources");
  assert.equal(sources.length, 1);
  const kept = (sources[0].metadata as { sources: Array<Record<string, unknown>> })
    .sources;
  assert.deepEqual(
    kept.map((row) => row.n),
    [1],
  );
  assert.equal(kept[0].url, intact);
  assert.equal((kept[0].url as string).length, 632);
  assert.ok((kept[0].title as string).length <= 120);
  assert.equal(preview.truncated, true);
});

test("a preview keeps a legacy turn's final source order", () => {
  // Before turn-global numbering each `sources` event numbered its rows from
  // one and the last complete list replaced the earlier numbering. The seed's
  // [A, B] must not shift the final [A, B, C]: marker [3] names C.
  const rowA = { type: "web", url: "https://first.example/a", title: "A" };
  const rowB = { type: "web", url: "https://first.example/b", title: "B" };
  const rowC = {
    type: "rag",
    kb_name: "math kb",
    document_key: "unit/source.pdf",
    page: 12,
  };
  const preview = compactTracePreview([
    {
      ...event("sources", "", { sources: [rowA, rowB] }),
      seq: 2,
      turn_id: "turn-1",
    },
    {
      ...event("sources", "", { sources: [rowA, rowB, rowC] }),
      seq: 3,
      turn_id: "turn-1",
    },
    { ...event("done", "", { status: "completed" }), seq: 4 },
  ]);

  const sources = preview.events.filter((item) => item.type === "sources");
  assert.equal(sources.length, 1);
  const rows = (
    sources[0].metadata as { sources: Array<Record<string, unknown>> }
  ).sources;
  assert.deepEqual(
    rows.map((row) => row.url ?? row.page),
    ["https://first.example/a", "https://first.example/b", 12],
  );
});

test("a preview keeps the seed rows of a disjoint legacy tool event", () => {
  // A TypeScript-native turn has no `n`: the KB seed emits its rows before
  // the loop, and the loop's final event carries only its own tools' rows.
  // Keeping only the last event dropped the seed, so [1] named the tool.
  const seedChunk = (page: number) => ({
    type: "rag",
    kb_name: "math kb",
    document_key: "unit/source.pdf",
    file_name: "source.pdf",
    page,
    chunk_id: `unit/source.pdf:${page}:1`,
    score: 0.9,
    content: `seeded passage on page ${page}`,
  });
  const toolChunk = {
    ...seedChunk(20),
    chunk_id: "unit/source.pdf:20:2",
    score: 0.8,
    content: "a later rag call's passage",
  };
  const preview = compactTracePreview([
    {
      ...event("sources", "", { sources: [seedChunk(12), seedChunk(13)] }),
      seq: 2,
      turn_id: "turn-1",
    },
    {
      // The seed's page-12 chunk retrieved again: a re-read keeps its chunk
      // id while its score changes, so it stays at its first position.
      ...event("sources", "", {
        sources: [{ ...seedChunk(12), score: 0.4 }, toolChunk],
      }),
      seq: 7,
      turn_id: "turn-1",
    },
    { ...event("done", "", { status: "completed" }), seq: 8, turn_id: "turn-1" },
  ]);

  assert.equal(preview.truncated, false);
  const sources = preview.events.filter((item) => item.type === "sources");
  assert.equal(sources.length, 1);
  const rows = (
    sources[0].metadata as { sources: Array<Record<string, unknown>> }
  ).sources;
  assert.deepEqual(
    rows.map((row) => row.page),
    [12, 13, 20],
  );
});

test("legacy citations keep distinct blocks from the same page after a saved turn is reopened", () => {
  const first = {
    type: "rag",
    kb_name: "math kb",
    document_key: "unit/source.pdf",
    page: 12,
    block_ids: ["block-a"],
    title: "Block A",
  };
  const second = { ...first, block_ids: ["block-b"], title: "Block B" };
  const preview = compactTracePreview([
    {
      ...event("sources", "", { sources: [first] }),
      seq: 2,
      turn_id: "turn-1",
    },
    {
      ...event("sources", "", { sources: [second] }),
      seq: 3,
      turn_id: "turn-1",
    },
    { ...event("done", "", { status: "completed" }), seq: 4, turn_id: "turn-1" },
  ]);

  const source = preview.events.find(item => item.type === "sources");
  const rows = (source?.metadata as { sources: Array<Record<string, unknown>> }).sources;
  assert.deepEqual(rows.map(row => row.title), ["Block A", "Block B"]);
  assert.equal(preview.truncated, false);
});

test("the merged sources event spends one of the preview's event slots", () => {
  // Selection fills `maxEvents` ordinary rows and then appended the sources
  // event, so a bounded preview came out one event over its budget.
  const events: StreamEvent[] = [
    ...Array.from({ length: 6 }, (_, index) => ({
      ...event("tool_result", `row-${index}`),
      seq: index + 1,
      turn_id: "turn-1",
    })),
    {
      ...event("sources", "", {
        sources: [{ type: "web", url: "https://example.com/paper" }],
      }),
      seq: 7,
      turn_id: "turn-1",
    },
    {
      ...event("done", "", { status: "completed" }),
      seq: 8,
      turn_id: "turn-1",
    },
  ];

  const preview = compactTracePreview(events, 5);

  assert.equal(preview.events.length, 5);
  assert.equal(
    preview.events.filter((item) => item.type === "sources").length,
    1,
  );
  assert.equal(preview.events.at(-1)?.type, "sources");
  assert.equal(
    preview.events.some((item) => item.type === "done"),
    true,
  );
  assert.equal(preview.truncated, true);
});

test("the sources slot is only reserved when a source row will be kept", () => {
  // A citation row that survives row-level bounding can still miss the byte
  // budget left after the ordinary rows. The reserved event slot used to stay
  // empty in that case, costing the preview one ordinary row it could show.
  const events: StreamEvent[] = [
    ...Array.from({ length: 5 }, (_, index) => ({
      ...event("tool_result", `row-${index}`),
      seq: index + 1,
      turn_id: "turn-1",
    })),
    {
      ...event("sources", "", {
        sources: [
          { n: 1, type: "web", url: `https://example.com/${"b".repeat(1500)}` },
        ],
      }),
      seq: 6,
      turn_id: "turn-1",
    },
    {
      ...event("done", "", { status: "completed" }),
      seq: 7,
      turn_id: "turn-1",
    },
  ];

  const cramped = compactTracePreview(events, 3, 1600);

  // Nothing fit after the ordinary rows, so the slot goes back to them.
  assert.deepEqual(
    cramped.events.map((item) => item.type),
    ["tool_result", "tool_result", "done"],
  );
  assert.equal(cramped.truncated, true);

  const roomy = compactTracePreview(events, 3, 2000);

  // With room for the row, the sources event keeps the reserved slot.
  assert.deepEqual(
    roomy.events.map((item) => item.type),
    ["tool_result", "done", "sources"],
  );
});

test("a preview drops a whole legacy group when one row must go", () => {
  // A legacy marker is a position in the reference list. Dropping only the
  // over-long middle row would slide the third row into position two, so
  // marker [2] would open the wrong book page. The group is all-or-nothing.
  const oversized = `https://example.com/${"b".repeat(5_000)}`;
  const preview = compactTracePreview([
    {
      ...event("sources", "", {
        sources: [
          { type: "web", url: "https://example.com/first", title: "first" },
          { type: "web", url: oversized, title: "middle" },
          {
            type: "rag",
            kb_name: "math kb",
            document_key: "unit/source.pdf",
            page: 12,
          },
        ],
      }),
      seq: 1,
      turn_id: "turn-1",
    },
    { ...event("done", "", { status: "completed" }), seq: 2 },
  ]);

  // No legacy row is left, so position two cannot name the third row.
  assert.deepEqual(
    preview.events.map((item) => item.type),
    ["done"],
  );
  assert.equal(preview.truncated, true);
});

test("a boolean n is not a citation number", () => {
  // Python rejects booleans; `Number(true)` is 1 in JavaScript. Reading it
  // as numbered let it claim `n = 1` and hide the row that really carries it.
  const preview = compactTracePreview([
    {
      ...event("sources", "", {
        sources: [
          { n: true, type: "web", url: "https://example.com/bool" },
          { n: 1, type: "web", url: "https://example.com/one" },
        ],
      }),
      seq: 1,
      turn_id: "turn-1",
    },
    { ...event("done", "", { status: "completed" }), seq: 2 },
  ]);

  const sources = preview.events.filter((item) => item.type === "sources");
  const rows = (
    sources[0].metadata as { sources: Array<Record<string, unknown>> }
  ).sources;
  // The numbered row keeps its number; the boolean row is legacy and follows.
  assert.deepEqual(
    rows.map((row) => row.url),
    ["https://example.com/one", "https://example.com/bool"],
  );
});

test("a preview lets a later valid copy of a dropped number through", () => {
  // The first copy of `n` is dropped for its over-long URL; the number is
  // only owned once a copy survives, so the second copy still resolves.
  const oversized = `https://example.com/${"b".repeat(5_000)}`;
  const preview = compactTracePreview([
    {
      ...event("sources", "", {
        sources: [
          { n: 1, type: "web", url: oversized, title: "oversized" },
          { n: 1, type: "web", url: "https://example.com/kept", title: "kept" },
        ],
      }),
      seq: 1,
      turn_id: "turn-1",
    },
    { ...event("done", "", { status: "completed" }), seq: 2 },
  ]);

  const sources = preview.events.filter((item) => item.type === "sources");
  assert.equal(sources.length, 1);
  const kept = (
    sources[0].metadata as { sources: Array<Record<string, unknown>> }
  ).sources;
  assert.deepEqual(
    kept.map((row) => row.n),
    [1],
  );
  assert.equal(kept[0].url, "https://example.com/kept");
  assert.equal(preview.truncated, true);
});

test("a preview keeps the lowest source numbers before the row cap", () => {
  const rows = Array.from({ length: 250 }, (_, index) => ({
    n: 250 - index,
    type: "web",
    url: `https://example.com/${250 - index}`,
  }));

  const preview = compactTracePreview([
    {
      ...event("sources", "", { sources: rows }),
      seq: 1,
      turn_id: "turn-1",
    },
    { ...event("done", "", { status: "completed" }), seq: 2 },
  ]);

  const sources = preview.events.filter((item) => item.type === "sources");
  const kept = (sources[0].metadata as { sources: Array<{ n: number }> }).sources;
  assert.deepEqual(
    kept.map((row) => row.n),
    Array.from({ length: 200 }, (_, index) => index + 1),
  );
  assert.equal(preview.truncated, true);
});
