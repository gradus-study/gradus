// Modified by the Gradus project, 2026.
// Checks the TypeScript trace reducer against shared Python parity cases.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";

import type { StreamEvent } from "../../features/chat/model/protocol";
import { compactTracePreview } from "../../features/chat/trace/memory";
import parityFixtures from "../fixtures/trace-preview-parity.json";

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
