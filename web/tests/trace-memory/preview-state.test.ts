// Modified by the Gradus project, 2026.
// Covers preview retention, semantic priority, source merging, and cache limits.
import assert from "node:assert/strict";
import test from "node:test";

import { MAX_LEGACY_PAYLOAD_CHARS, TraceCache, compactTracePreview, settleMessageTrace } from "../../features/chat/trace/memory";
import { event } from "../helpers/trace-memory-support";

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
