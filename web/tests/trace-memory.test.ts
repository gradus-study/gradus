// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";

import type { StreamEvent } from "../features/chat/model/protocol";
import {
  MAX_LEGACY_PAYLOAD_CHARS,
  TraceCache,
  compactTracePreview,
  settleMessageTrace,
  traceSettleAction,
} from "../features/chat/trace/memory";
import parityFixtures from "./fixtures/trace-preview-parity.json";

function event(
  type: StreamEvent["type"],
  content = "",
  metadata: Record<string, unknown> = {},
): StreamEvent {
  return {
    type,
    source: "chat",
    stage: "",
    content,
    metadata,
    timestamp: 1,
  };
}

test("trace previews keep semantic state and bound legacy payloads", () => {
  const preview = compactTracePreview([
    event("content", "delta"),
    event("tool_result", "x".repeat(MAX_LEGACY_PAYLOAD_CHARS + 2)),
    event("result", "", { summary: "ok" }),
    event("done", "", { status: "completed" }),
  ]);

  assert.equal(preview.truncated, true);
  assert.deepEqual(
    preview.events.map((item) => item.type),
    ["tool_result", "result", "done"],
  );
  const bounded = preview.events[0].content ?? "";
  assert.equal(
    bounded.length,
    MAX_LEGACY_PAYLOAD_CHARS + "...[truncated]".length,
  );
});

test("expanded trace cache evicts the oldest message beyond five entries", () => {
  const cache = new TraceCache(5);
  for (let index = 0; index < 6; index += 1) {
    cache.retain(`session:${index}`, { events: [event("done")] });
  }

  const evicted = cache.release("session:0");
  assert.equal(evicted, undefined);
  assert.equal(cache.has("session:1"), true);
  assert.equal(cache.has("session:5"), true);
  assert.equal(cache.size, 5);
});

test("trace previews preserve early critical state before the event cap", () => {
  const preview = compactTracePreview(
    [
      event("content", "", { ask_user: true }),
      event("tool_result"),
      event("tool_result"),
      event("done"),
    ],
    2,
  );

  assert.deepEqual(
    preview.events.map((item) => item.type),
    ["content", "done"],
  );
});

test("a posed mastery question outranks trace rows the same way a card does", () => {
  // The card has its own metadata key now; the compactor had to learn it, or
  // a long course turn dropped the question and kept the chatter.
  const preview = compactTracePreview(
    [
      event("tool_result", "", {
        tool_metadata: { mastery_question: { question_id: "q-1" } },
      }),
      event("tool_result"),
      event("tool_result"),
      event("done"),
    ],
    2,
  );

  assert.equal(
    preview.events.some(
      (item) =>
        (
          (item.metadata as { tool_metadata?: { mastery_question?: unknown } })
            ?.tool_metadata ?? {}
        ).mastery_question !== undefined,
    ),
    true,
  );
});

test("trace previews merge sources so a reopened answer keeps its rows", () => {
  // The collapsed message is what a history chat renders before anyone opens
  // the "completed" row, and its `[1]`/`[2]` markers need these rows to point
  // at the book page and the web page.
  const preview = compactTracePreview([
    event("content", "A claim [1] and [2]."),
    {
      ...event("sources", "", {
        sources: [
          {
            n: 1,
            type: "rag",
            kb_name: "math kb",
            document_key: "unit/source.pdf",
            page: 12,
          },
        ],
      }),
      seq: 2,
      turn_id: "turn-1",
    },
    {
      ...event("sources", "", {
        sources: [
          { n: 2, type: "web", url: "https://example.com/paper" },
        ],
      }),
      seq: 3,
      turn_id: "turn-1",
    },
    { ...event("done", "", { status: "completed" }), seq: 4 },
  ]);

  assert.equal(preview.events.some((item) => item.type === "content"), false);
  const sources = preview.events.filter((item) => item.type === "sources");
  assert.equal(sources.length, 1);
  const rows = (sources[0].metadata as { sources: Array<{ n: number }> }).sources;
  assert.deepEqual(rows.map((row) => row.n), [1, 2]);
});

test("a turn of only sources and done is not reported truncated", () => {
  // `semantic` holds every semantic event except the merged `sources` rows.
  // Comparing the raw event count against it reported a complete turn as
  // truncated, so `loadMessageTrace` fetched the same trace again. Python
  // counts `sources` as semantic; this now matches it.
  const events = [
    {
      ...event("sources", "", {
        sources: [{ n: 1, type: "web", url: "https://example.com/paper" }],
      }),
      seq: 1,
      turn_id: "turn-1",
    },
    { ...event("done", "", { status: "completed" }), seq: 2 },
  ];
  const preview = compactTracePreview(events);

  assert.equal(preview.truncated, false);
  assert.deepEqual(
    preview.events.map((item) => item.type),
    ["done", "sources"],
  );
  // This is the flag `loadMessageTrace` reads before deciding to re-fetch.
  assert.equal(settleMessageTrace(events, "turn-1").trace.truncated, false);
});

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

test("settling a message keeps its card and stamps where the answer was cut", () => {
  const card = event("tool_result", "", {
    call_id: "tool-1",
    tool_metadata: {
      ask_user: { questions: [{ id: "q1", prompt: "Pick one" }] },
    },
  });
  const settled = settleMessageTrace(
    [
      {
        ...event("content", "preamble ", {
          call_id: "round-1",
          call_kind: "agent_loop_round",
        }),
        seq: 1,
      },
      {
        ...event("progress", "", {
          call_id: "round-1",
          trace_kind: "call_status",
          call_state: "complete",
          call_role: "narration",
          answer_visible: true,
        }),
        seq: 2,
      },
      {
        ...event("content", "Two ways.\n\n", {
          call_id: "round-2",
          call_kind: "agent_loop_round",
        }),
        seq: 3,
      },
      { ...card, seq: 4 },
      {
        ...event("progress", "", {
          ask_user_resolved: true,
          ask_user_tool_call_id: "tool-1",
        }),
        seq: 5,
      },
      {
        ...event("content", "Because B.", {
          call_id: "round-3",
          call_kind: "agent_loop_round",
        }),
        seq: 6,
      },
      { ...event("done", "", { status: "completed" }), seq: 7 },
    ],
    "turn-1",
  );

  assert.deepEqual(
    settled.events.map((item) => item.type),
    ["tool_result", "progress", "done"],
  );
  // The commentary the turn opened with is answer text too, so the boundary
  // the card was cut at counts it.
  assert.equal(
    settled.events[1].metadata?.assistant_content_offset,
    "preamble Two ways.\n\n".length,
  );
  assert.deepEqual(settled.trace, {
    turn_id: "turn-1",
    total: 7,
    last_seq: 7,
    truncated: true,
    // Measured over the full stream, before the preview drops the events that
    // mark where the turn began — this fixture stamps every event at 1.
    started_at: 1,
    ended_at: 1,
  });
});

/* ------------------------------------------------------------------ */
/*  Deferred compaction                                                */
/* ------------------------------------------------------------------ */

const assistant = (
  id: number,
  events: StreamEvent[],
  trace?: Record<string, unknown>,
) => ({ id, role: "assistant", events, ...(trace ? { trace } : {}) });

test("the turn that just finished keeps the events it streamed", () => {
  // Trading them for a preview here is what made opening a just-finished
  // trace blank out its reasoning, hitch on a fetch, and then repaint.
  assert.equal(
    traceSettleAction(assistant(7, [event("thinking", "…")]), 7),
    "keep",
  );
});

test("the turn before it is the one compacted instead", () => {
  // Still holding everything it streamed (events.length >= total), and no
  // longer the turn being looked at.
  assert.equal(
    traceSettleAction(
      assistant(5, [event("thinking", "…"), event("done")], {
        turn_id: "t5",
        total: 2,
      }),
      7,
    ),
    "compact",
  );
});

test("a turn already down to its preview is left alone", () => {
  // Its list is shorter than the stream it came from, so there is nothing
  // left to compact and re-settling would only churn the message.
  assert.equal(
    traceSettleAction(assistant(5, [event("done")], { turn_id: "t5", total: 9 }), 7),
    "skip",
  );
});

test("nothing is compacted on the strength of a message with no turn", () => {
  assert.equal(traceSettleAction(assistant(5, [event("done")]), 7), "skip");
  assert.equal(
    traceSettleAction({ id: 6, role: "user", events: [] }, 7),
    "skip",
  );
});

type GeneratedRowBlock = {
  count: number;
  n_from?: number;
  n_step?: number;
  type?: string;
  fill?: string;
  url?: string;
  url_prefix?: string;
  title_chars?: number;
  page_label_chars?: number;
  kind_chars?: number;
  title_fill?: string;
  page_label_fill?: string;
  kind_fill?: string;
};

type GeneratedEvent = {
  type: string;
  seq?: number;
  metadata?: Record<string, unknown>;
  row_blocks?: GeneratedRowBlock[];
};

type ParityCase = {
  name: string;
  events?: unknown[];
  generate?: { fill: string; events: GeneratedEvent[] };
  expected: {
    events?: unknown[];
    truncated: boolean;
    kept_rows?: number;
    kept_n?: number[];
    sha256?: string;
  };
};

/** Rebuild a generated vector's events; mirrors `_expand_events` in Python. */
function expandGeneratedEvents(generate: {
  fill: string;
  events: GeneratedEvent[];
}): unknown[] {
  const events: unknown[] = [];
  for (const spec of generate.events) {
    if (!spec.row_blocks) {
      events.push({ ...spec });
      continue;
    }
    const rows: Array<Record<string, unknown>> = [];
    for (const block of spec.row_blocks) {
      const blockFill = block.fill ?? generate.fill;
      for (let index = 0; index < block.count; index += 1) {
        const row: Record<string, unknown> = {};
        if (block.n_from !== undefined) {
          row.n = block.n_from + index * (block.n_step ?? 1);
        }
        row.type = block.type ?? "web";
        if (block.url_prefix !== undefined) {
          row.url = `${block.url_prefix}${index + 1}`;
        } else if (block.url !== undefined) {
          row.url = block.url;
        }
        for (const [field, chars, fieldFill] of [
          ["title", block.title_chars, block.title_fill],
          ["page_label", block.page_label_chars, block.page_label_fill],
          ["kind", block.kind_chars, block.kind_fill],
        ] as const) {
          if (chars) row[field] = (fieldFill ?? blockFill).repeat(chars);
        }
        rows.push(row);
      }
    }
    events.push({
      type: spec.type,
      seq: spec.seq,
      metadata: { ...spec.metadata, sources: rows },
    });
  }
  return events;
}

/** JSON with keys sorted at every level, matching Python's `sort_keys=True`. */
function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJson(item)).join(",")}]`;
  }
  if (value !== null && typeof value === "object") {
    const record = value as Record<string, unknown>;
    const fields = Object.keys(record)
      .sort()
      .map((key) => `${JSON.stringify(key)}:${canonicalJson(record[key])}`);
    return `{${fields.join(",")}}`;
  }
  return JSON.stringify(value) ?? "null";
}

function sourceRowsOf(events: StreamEvent[]): unknown[] {
  const sources = events.find((event) => event.type === "sources");
  const rows = sources?.metadata.sources;
  return Array.isArray(rows) ? rows : [];
}

test("the trace reducer matches Python on the shared parity fixture", () => {
  // Both sides trim on their own; one fixture holds the synthetic event
  // sequences and the one preview both implementations must produce. The
  // large vectors carry a generation recipe instead: each side expands it and
  // checks its own output against the same digest.
  const fixture = parityFixtures as unknown as { cases: ParityCase[] };

  assert.ok(fixture.cases.length > 0);
  for (const item of fixture.cases) {
    const events = item.generate
      ? expandGeneratedEvents(item.generate)
      : item.events;
    assert.ok(events, item.name);
    const preview = compactTracePreview(events as StreamEvent[]);

    assert.equal(preview.truncated, item.expected.truncated, item.name);
    if (!item.generate) {
      assert.deepEqual(preview.events, item.expected.events, item.name);
      continue;
    }

    assert.ok(item.expected.sha256, item.name);
    const rows = sourceRowsOf(preview.events);
    const keptN = rows
      .map((row) =>
        row !== null && typeof row === "object" && !Array.isArray(row)
          ? (row as { n?: unknown }).n
          : undefined,
      )
      .filter((n): n is number => typeof n === "number" && Number.isInteger(n));
    assert.equal(rows.length, item.expected.kept_rows, item.name);
    assert.deepEqual(keptN, item.expected.kept_n, item.name);
    assert.equal(
      createHash("sha256")
        .update(
          canonicalJson({
            events: preview.events,
            truncated: preview.truncated,
          }),
        )
        .digest("hex"),
      item.expected.sha256,
      item.name,
    );
  }
});
