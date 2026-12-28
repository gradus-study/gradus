// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/trace/memory.ts.

import type { StreamEvent } from "./protocol";
import { shouldAppendEventContent } from "./stream";
import tracePreviewContract from "@/contracts/schema/trace-preview.json";

// Bounds and the source-field whitelist come from the backend-owned contract,
// so the Python preview and this reducer cannot drift. Regenerate it with
// `python scripts/export_frontend_contracts.py` after changing
// `deeptutor/services/session/event_preview.py`.
export const MAX_PREVIEW_EVENTS = tracePreviewContract.max_events;
export const MAX_PREVIEW_BYTES = tracePreviewContract.max_bytes;
export const MAX_LEGACY_PAYLOAD_CHARS = tracePreviewContract.max_legacy_payload_chars;

const TERMINAL_TYPES = new Set(["done", "error", "cancelled"]);
const utf8Encoder = new TextEncoder();
const SEMANTIC_TYPES = new Set([
  "done",
  "error",
  "cancelled",
  "result",
  "tool_call",
  "tool_result",
  // A turn's citation markers resolve from the rows on its `sources`
  // events. They are not working-out, but a preview that drops them leaves a
  // reopened answer on `#references` until the full trace is fetched, so they
  // survive as one merged row set below.
  "sources",
]);

/** Citation rows have their own budget inside the preview. */
const MAX_PREVIEW_SOURCE_ROWS = tracePreviewContract.max_source_rows;
const MAX_PREVIEW_SOURCE_BYTES = tracePreviewContract.max_source_bytes;
/**
 * A URL or document locator is never cut: half a URL is not a link and half a
 * document key names the wrong book. A row over this limit is dropped instead,
 * leaving its marker on the `#references` fallback.
 */
const MAX_PREVIEW_SOURCE_LOCATOR_CHARS = tracePreviewContract.max_source_locator_chars;
/** A previewed row keeps only a short label; the full trace has the rest. */
const MAX_PREVIEW_SOURCE_TITLE_CHARS = tracePreviewContract.max_source_title_chars;

/**
 * The fields the citation resolver reads (`web/core/answer/citation-targets.ts`):
 * row number, kind, web address, book name and document key, page, and title.
 * Passage text, scores and retrieval diagnostics stay in the full trace.
 */
const PREVIEW_SOURCE_FIELDS = new Set<string>(tracePreviewContract.source_fields);
const PREVIEW_SOURCE_DOCUMENT_KEY_FIELDS: readonly string[] =
  tracePreviewContract.source_document_key_fields;
const PREVIEW_SOURCE_TITLE_FIELDS = new Set<string>(tracePreviewContract.source_title_fields);

/** Text of a source field, trimmed; empty for anything else. */
function sourceText(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

/** The book a retrieval row belongs to, however the pipeline named it. */
function sourceDocumentKey(row: Record<string, unknown>): string {
  return (
    sourceText(row.document_key) ||
    sourceText(row.documentKey) ||
    sourceText(row.source) ||
    sourceText(row.source_path) ||
    sourceText(row.file_name)
  );
}

function sourcePageNumber(value: unknown): number | null {
  if (typeof value === "boolean") return null;
  const number = typeof value === "number" ? value : Number(value);
  return Number.isSafeInteger(number) && number >= 1 ? number : null;
}

function sourceIndexPageNumber(value: unknown): number | null {
  if (typeof value === "boolean") return null;
  const number = typeof value === "number" ? value : Number(value);
  return Number.isSafeInteger(number) && number >= 0 ? number + 1 : null;
}

/**
 * The identity a source row keeps across `sources` events.
 *
 * A legacy or TypeScript-native turn emits unnumbered rows in more than one
 * event — the KB seed first, then each tool's rows — and a later aggregate
 * can re-list an earlier row. The preview must collapse that repeat into the
 * first position, because a marker is a position in the list the answer was
 * written against; counting it again would pull every later marker up one.
 *
 * A chunk id names the passage within its document and survives a re-read
 * whose score or content changed. Without one, the sorted block ids name a
 * `fulltext_index` chunk, and the opening of the passage separates chunks that share
 * a page. Web rows fall back to their URL; only a row with none of those uses
 * a projection of its stable fields. Two rows inside one event are not
 * deduplicated: that event listed them twice.
 */
function sourceIdentity(row: unknown): string | null {
  if (!row || typeof row !== "object" || Array.isArray(row)) return null;
  const source = row as Record<string, unknown>;
  const kbName = sourceText(source.kb_name);
  const documentKey = sourceDocumentKey(source);
  const scope = `${kbName}:${documentKey}`;
  const chunkId = sourceText(source.chunk_id) || sourceText(source.chunkId);
  if (chunkId) return `chunk:${scope}:${chunkId}`;
  const page =
    sourcePageNumber(source.page ?? source.page_number) ??
    sourceIndexPageNumber(source.page_index);
  if (kbName && documentKey && page) {
    const rawBlocks = source.block_ids;
    const blockIds = Array.isArray(rawBlocks)
      ? rawBlocks
          .map((block) => String(block).trim())
          .filter(Boolean)
          .sort()
      : [];
    if (blockIds.length > 0) {
      return `blocks:${scope}:${page}:${blockIds.join("\u0000")}`;
    }
    // `fulltext_index` rows carry `snippet` rather than `content`; either is the
    // passage whose opening separates chunks that share a page.
    const passage =
      sourceText(source.content) ||
      sourceText(source.text) ||
      sourceText(source.snippet);
    return `page:${scope}:${page}:${passage.slice(0, 80)}`;
  }
  const url = sourceText(source.url);
  if (url) return `url:${url}`;
  try {
    // Retrieval re-runs change the score, rank, alignment and timestamps of
    // the same source, so only fields that name it take part.
    const stableFields = [
      "type",
      "kind",
      "source_type",
      "kb_name",
      "document_key",
      "documentKey",
      "source",
      "source_path",
      "file_name",
      "title",
      "label",
      "name",
      "book",
      "book_name",
      "page",
      "page_number",
      "page_index",
      "page_label",
      "section",
      "locator_kind",
      "block_ids",
      "chunk_id",
      "chunkId",
      "source_digest",
      "asset_id",
      "visual_asset_id",
      "url",
      "href",
      "doi",
      "arxiv_id",
      "authors",
      "year",
      "published",
      "content",
      "text",
      "snippet",
      "query",
      "presentation",
    ];
    const stable: Record<string, unknown> = {};
    for (const field of [...stableFields].sort()) {
      if (field in source) stable[field] = source[field];
    }
    return `row:${JSON.stringify(stable)}`;
  } catch {
    return null;
  }
}

function metadata(event: StreamEvent): Record<string, unknown> {
  return (event.metadata ?? {}) as Record<string, unknown>;
}

/**
 * Whether this event posed or resolved a card — a question either way.
 *
 * Both channels count: the generic `ask_user` card and the mastery course's
 * own question card. A card is the one row a settled message cannot render
 * without, so dropping one from a preview leaves the learner looking at a
 * question that is no longer there.
 */
const CARD_METADATA_KEYS = ["ask_user", "mastery_question"] as const;

function carriesCard(event: StreamEvent): boolean {
  const meta = metadata(event);
  if (meta.ask_user_resolved) return true;
  const toolMetadata = meta.tool_metadata;
  const nested =
    typeof toolMetadata === "object" && toolMetadata !== null
      ? (toolMetadata as Record<string, unknown>)
      : null;
  return CARD_METADATA_KEYS.some(
    (key) => meta[key] || (nested && key in nested),
  );
}

/** What the learner sent mid-turn: conversation, not working-out. */
function carriesLearnerWords(event: StreamEvent): boolean {
  return metadata(event).trace_kind === "user_input";
}

function isSemantic(event: StreamEvent): boolean {
  if (SEMANTIC_TYPES.has(String(event.type ?? ""))) return true;
  return carriesCard(event) || carriesLearnerWords(event);
}

function isCritical(event: StreamEvent): boolean {
  if (
    TERMINAL_TYPES.has(String(event.type ?? "")) ||
    String(event.type ?? "") === "result"
  ) {
    return true;
  }
  return carriesCard(event) || carriesLearnerWords(event);
}

function boundLegacyPayload(event: StreamEvent): StreamEvent {
  let changed = false;
  const next = { ...event } as StreamEvent & { _truncated?: boolean };
  if (
    typeof event.content === "string" &&
    event.content.length > MAX_LEGACY_PAYLOAD_CHARS
  ) {
    next.content = `${event.content.slice(0, MAX_LEGACY_PAYLOAD_CHARS)}...[truncated]`;
    changed = true;
  }
  const meta = metadata(event);
  const toolMetadata = meta.tool_metadata;
  if (typeof toolMetadata === "object" && toolMetadata !== null) {
    const boundedToolMetadata = {
      ...(toolMetadata as Record<string, unknown>),
    };
    for (const field of ["content", "answer"] as const) {
      const value = boundedToolMetadata[field];
      if (
        typeof value === "string" &&
        value.length > MAX_LEGACY_PAYLOAD_CHARS
      ) {
        boundedToolMetadata[field] =
          `${value.slice(0, MAX_LEGACY_PAYLOAD_CHARS)}...[truncated]`;
        changed = true;
      }
    }
    if (changed)
      next.metadata = { ...meta, tool_metadata: boundedToolMetadata };
  }
  return (changed ? next : event) as StreamEvent;
}

export function compactTracePreview(
  events: StreamEvent[],
  maxEvents = MAX_PREVIEW_EVENTS,
  maxBytes = MAX_PREVIEW_BYTES,
): { events: StreamEvent[]; truncated: boolean } {
  // Source rows are merged into one event below: a turn can emit several
  // `sources` events, and a reopened answer resolves its markers from their
  // rows. Separate preview entries could lose one to the event or byte
  // budget, silently renumbering the rest.
  const semantic: StreamEvent[] = [];
  let semanticEventCount = 0;
  let citationEvent: StreamEvent | null = null;
  const citationEventsRows: unknown[][] = [];
  for (const event of events) {
    if (!isSemantic(event)) continue;
    semanticEventCount += 1;
    if (event.type === "sources") {
      citationEvent ??= event;
      const rows = event.metadata?.sources;
      if (Array.isArray(rows)) citationEventsRows.push(rows);
      continue;
    }
    semantic.push(event);
  }
  const sourceNumber = (row: unknown): number | null => {
    if (!row || typeof row !== "object") return null;
    const value = (row as Record<string, unknown>).n;
    if (value === null || value === undefined || value === "") return null;
    // `Number(true)` is 1. A boolean is not a citation number, and Python
    // rejects it, so accepting it here would renumber every row after it.
    const number =
      typeof value === "number"
        ? value
        : typeof value === "string"
          ? Number(value)
          : Number.NaN;
    return Number.isSafeInteger(number) && number >= 1 ? number : null;
  };
  const boundedSourceRow = (
    row: Record<string, unknown>,
  ): Record<string, unknown> | null => {
    const hasDocumentKey = PREVIEW_SOURCE_DOCUMENT_KEY_FIELDS.some((field) => {
      const value = row[field];
      return typeof value === "string" && value.trim().length > 0;
    });
    const bounded: Record<string, unknown> = {};
    for (const field of PREVIEW_SOURCE_FIELDS) {
      if (!(field in row)) continue;
      const value = row[field];
      if (
        PREVIEW_SOURCE_TITLE_FIELDS.has(field) ||
        (field === "file_name" && hasDocumentKey)
      ) {
        bounded[field] =
          typeof value === "string"
            ? value.slice(0, MAX_PREVIEW_SOURCE_TITLE_CHARS)
            : value;
        continue;
      }
      if (
        typeof value === "string" &&
        value.length > MAX_PREVIEW_SOURCE_LOCATOR_CHARS
      ) {
        return null;
      }
      bounded[field] = value;
    }
    return Object.keys(bounded).length ? bounded : null;
  };

  const seenNumbers = new Set<number>();
  const numberedRows: Array<[number, Record<string, unknown>]> = [];
  const unnumberedRaw: unknown[] = [];
  const seenUnnumbered = new Set<string>();
  let sourcesTruncated = false;
  for (const rows of citationEventsRows) {
    const repeated: string[] = [];
    for (const row of rows) {
      if (!row || typeof row !== "object" || Array.isArray(row)) {
        unnumberedRaw.push(row);
        continue;
      }
      const record = row as Record<string, unknown>;
      const number = sourceNumber(record);
      if (number === null) {
        // A legacy or TS-native turn's rows are numbered by position over
        // every event, seed first. A later aggregate that re-lists a row
        // keeps the first position; counting it again would pull every later
        // marker up one.
        const identity = sourceIdentity(record);
        if (identity !== null && seenUnnumbered.has(identity)) continue;
        unnumberedRaw.push(record);
        if (identity !== null) repeated.push(identity);
        continue;
      }
      // A later event that aggregates earlier rows repeats their numbers;
      // the first copy is the one the backend numbered.
      if (seenNumbers.has(number)) continue;
      const bounded = boundedSourceRow(record);
      if (!bounded) {
        sourcesTruncated = true;
        continue;
      }
      // Only a kept row owns its number: an over-long locator drops the row,
      // so a later copy of the same `n` has to get its chance.
      seenNumbers.add(number);
      numberedRows.push([number, bounded]);
    }
    // Scope repeats to earlier events: two rows in one event are two
    // positions in that event's own list.
    for (const identity of repeated) seenUnnumbered.add(identity);
  }
  // A legacy marker names a position in the unnumbered list, so dropping one
  // row in the middle would slide every later marker onto the wrong book page.
  // The group is all-or-nothing: if a row has to go, none of them stay and the
  // markers fall back to `#references` instead.
  const unnumberedRows: unknown[] = [];
  let legacyDropped = false;
  for (const row of unnumberedRaw) {
    if (!row || typeof row !== "object" || Array.isArray(row)) {
      unnumberedRows.push(row);
      continue;
    }
    const bounded = boundedSourceRow(row as Record<string, unknown>);
    if (!bounded) {
      legacyDropped = true;
      break;
    }
    unnumberedRows.push(bounded);
  }
  if (legacyDropped) {
    sourcesTruncated = true;
    unnumberedRows.length = 0;
  }
  numberedRows.sort((left, right) => left[0] - right[0]);
  let orderedSourceRows: unknown[] = [
    ...numberedRows.map(([, row]) => row),
    ...unnumberedRows,
  ];
  if (orderedSourceRows.length > MAX_PREVIEW_SOURCE_ROWS) {
    // A partial legacy group would answer markers with the wrong rows, so the
    // cap keeps the numbered rows and drops the group whole.
    orderedSourceRows = orderedSourceRows
      .slice(0, numberedRows.length)
      .slice(0, MAX_PREVIEW_SOURCE_ROWS);
    sourcesTruncated = true;
  }

  // The merged sources event is an ordinary preview event: it spends one of
  // `maxEvents`. Reserve that slot before filling the rest, or the preview
  // ends up one event over budget.
  const hasSourceRows =
    citationEvent !== null && orderedSourceRows.length > 0 && maxEvents > 0;
  const buildOrdinary = (reserveSourceSlot: boolean) => {
    const ordinaryBudget = Math.max(
      0,
      maxEvents - (reserveSourceSlot ? 1 : 0),
    );
    let criticalIndices = semantic.reduce<number[]>((indices, event, index) => {
      if (isCritical(event)) indices.push(index);
      return indices;
    }, []);
    if (criticalIndices.length > ordinaryBudget) {
      criticalIndices = criticalIndices.slice(-ordinaryBudget);
    }
    const selectedIndices = new Set(criticalIndices);
    for (let index = semantic.length - 1; index >= 0; index -= 1) {
      if (selectedIndices.size >= ordinaryBudget) break;
      selectedIndices.add(index);
    }
    const selected = semantic.filter((_, index) => selectedIndices.has(index));
    const result: StreamEvent[] = [];
    let usedBytes = 0;
    for (const source of selected) {
      const event = boundLegacyPayload(source);
      let size = utf8Encoder.encode(JSON.stringify(event)).length;
      if (result.length > 0 && usedBytes + size > maxBytes) continue;
      if (result.length === 0 && size > maxBytes) {
        const bounded = {
          type: event.type,
          source: "",
          stage: "",
          metadata: {},
          turn_id: event.turn_id,
          session_id: event.session_id,
          seq: event.seq,
          timestamp: event.timestamp,
          content: "...[truncated]",
          _truncated: true,
        };
        size = utf8Encoder.encode(JSON.stringify(bounded)).length;
        result.push(bounded as StreamEvent);
        usedBytes += size;
        continue;
      }
      result.push(event);
      usedBytes += size;
    }
    return { result, usedBytes, selected };
  };
  const fitSourceRows = (
    availableBytes: number,
  ): { event?: StreamEvent; dropped: boolean } | null => {
    if (!citationEvent || !hasSourceRows) return null;
    // Sources spend the same turn budget as every other preview row. They
    // have their own ceiling too, so citation rows alone cannot carry the
    // preview far past its byte budget.
    const sourceBudget = Math.min(
      MAX_PREVIEW_SOURCE_BYTES,
      Math.max(0, availableBytes),
    );
    const sourceMetadata = { ...citationEvent.metadata, sources: [] };
    let fittedRows: unknown[] = [];
    let dropped = false;
    for (const row of orderedSourceRows) {
      const candidate = {
        ...citationEvent,
        metadata: { ...sourceMetadata, sources: [...fittedRows, row] },
      };
      const size = utf8Encoder.encode(JSON.stringify(candidate)).length;
      if (size > sourceBudget) {
        dropped = true;
        break;
      }
      fittedRows = [...fittedRows, row];
    }
    if (fittedRows.length === 0) return { dropped };
    return {
      event: {
        ...citationEvent,
        metadata: { ...sourceMetadata, sources: fittedRows },
      } as StreamEvent,
      dropped,
    };
  };
  const reserveSourceSlot = hasSourceRows;
  let ordinary = buildOrdinary(reserveSourceSlot);
  let sourceFit = fitSourceRows(maxBytes - ordinary.usedBytes);
  if (reserveSourceSlot && !sourceFit?.event) {
    // No source row fit the bytes the ordinary rows left. The reserved slot
    // would stay empty, so hand it back to an ordinary row.
    ordinary = buildOrdinary(false);
    sourceFit = fitSourceRows(maxBytes - ordinary.usedBytes);
  }
  const result = [...ordinary.result];
  const selected = ordinary.selected;
  let sourceAppended = false;
  if (sourceFit?.event) {
    result.push(sourceFit.event);
    sourceAppended = true;
  }
  if (sourceFit?.dropped) sourcesTruncated = true;
  if (!result.some((event) => TERMINAL_TYPES.has(String(event.type ?? "")))) {
    const terminal = [...events]
      .reverse()
      .find((event) => TERMINAL_TYPES.has(String(event.type ?? "")));
    // The terminal state is worth a slot, but the preview still never
    // exceeds its event budget.
    if (terminal && result.length < maxEvents) result.push(terminal);
  }
  return {
    events: result,
    truncated:
      // `semantic` holds every semantic event except `sources`, which are
      // merged below. Count those too: a turn of only `sources` + `done` is
      // complete, and reporting it truncated makes `loadMessageTrace` fetch
      // the same trace again. This matches the Python rule.
      events.length !== semanticEventCount ||
      selected.length !== semantic.length ||
      result.length - (sourceAppended ? 1 : 0) !== selected.length ||
      (citationEvent !== null && !sourceAppended) ||
      sourcesTruncated,
  };
}

/**
 * Settle a finished message on the trace it keeps in memory: the compact
 * preview, plus the handle the disclosure needs to fetch the full trace back.
 *
 * Takes the message's own events, so it has to run where those are current —
 * in the reducer. The ``done`` frame lands in the same burst as the last
 * round's content, its tool call and any card it posed; a snapshot taken
 * outside the reducer misses that burst and settles the message on a trace
 * with no card in it and a clock that stops seconds early.
 *
 * Before compaction, each card resolution is stamped with the length of the
 * answer text streamed before it — the same ``assistant_content_offset`` the
 * backend writes when it persists the event. The preview drops the content
 * events, so this offset is what still says where the card sat in the text.
 */
export function settleMessageTrace(
  events: StreamEvent[],
  turnId: string | null,
  bounds?: MessageTraceMetadata,
): { events: StreamEvent[]; trace: MessageTraceMetadata } {
  let answerLength = 0;
  let lastSeq = 0;
  const stamped = events.map((event) => {
    lastSeq = Math.max(lastSeq, event.seq ?? 0);
    const meta = metadata(event);
    if (shouldAppendEventContent(event)) {
      answerLength += event.content.length;
      return event;
    }
    if (
      event.type === "progress" &&
      meta.ask_user_resolved &&
      meta.assistant_content_offset === undefined
    ) {
      return {
        ...event,
        metadata: { ...meta, assistant_content_offset: answerLength },
      } as StreamEvent;
    }
    return event;
  });
  const preview = compactTracePreview(stamped);
  const stamps = [
    bounds?.started_at,
    bounds?.ended_at,
    ...events.map((event) => event.timestamp),
  ].filter(
    (value): value is number =>
      typeof value === "number" && Number.isFinite(value),
  );
  return {
    events: preview.events,
    trace: {
      turn_id: turnId,
      total: events.length,
      last_seq: lastSeq,
      truncated: preview.truncated,
      // Measured over the full stream before it is previewed away, for the
      // same reason the server sends these: the preview drops the events that
      // mark where the turn started.
      ...(stamps.length
        ? { started_at: Math.min(...stamps), ended_at: Math.max(...stamps) }
        : {}),
    },
  };
}

/**
 * What settling a turn means for one message in the session.
 *
 * The compaction is deferred by one turn. The turn that just finished is the
 * one a reader is most likely to open, and trading its events for a preview
 * means the rows they were watching a second ago have to come back from the
 * server — the reasoning disappears from the trace, the fetch lands, and the
 * block jumps. Keeping the newest turn whole costs one turn's events; the turn
 * before it is compacted instead, which is what bounds the memory.
 */
export type TraceSettleAction = "keep" | "compact" | "skip";

export function traceSettleAction(
  message: {
    id?: number;
    role: string;
    events?: StreamEvent[];
    trace?: MessageTraceMetadata;
  },
  settledMessageId: number,
): TraceSettleAction {
  if (message.role !== "assistant") return "skip";
  if (message.id === settledMessageId) return "keep";
  // An older turn is due for compaction only while it is still holding every
  // event it streamed. ``total`` counts the full stream, so a message whose
  // list is shorter has already been previewed — or was loaded as one.
  const total = message.trace?.total ?? 0;
  if (!message.trace?.turn_id || !total) return "skip";
  return (message.events?.length ?? 0) >= total ? "compact" : "skip";
}

export interface TraceSnapshot {
  events: StreamEvent[];
  metadata?: MessageTraceMetadata;
}

export interface MessageTraceMetadata {
  turn_id?: string | null;
  total?: number;
  last_seq?: number;
  truncated?: boolean;
  /** Wall-clock start of the whole turn, epoch seconds. Supplied because the
   *  preview keeps only tool and terminal events: the moment the turn began
   *  is never among them, so timing the preview alone starts the clock at the
   *  first tool call. */
  started_at?: number | null;
  /** Wall-clock end of the whole turn, epoch seconds. */
  ended_at?: number | null;
}

export class TraceCache {
  private readonly entries = new Map<string, TraceSnapshot>();

  constructor(private readonly capacity = 5) {}

  retain(key: string, snapshot: TraceSnapshot): Array<[string, TraceSnapshot]> {
    this.entries.delete(key);
    this.entries.set(key, snapshot);
    const evicted: Array<[string, TraceSnapshot]> = [];
    while (this.entries.size > this.capacity) {
      const oldest = this.entries.keys().next().value;
      if (oldest === undefined) break;
      const released = this.release(oldest);
      if (released) evicted.push([oldest, released]);
    }
    return evicted;
  }

  release(key: string): TraceSnapshot | undefined {
    const snapshot = this.entries.get(key);
    this.entries.delete(key);
    return snapshot;
  }

  has(key: string): boolean {
    return this.entries.has(key);
  }

  clear(): void {
    this.entries.clear();
  }

  releaseExcept(keyPrefix: string): Array<[string, TraceSnapshot]> {
    const released: Array<[string, TraceSnapshot]> = [];
    for (const [key, snapshot] of this.entries) {
      if (key.startsWith(`${keyPrefix}:`)) continue;
      released.push([key, snapshot]);
      this.entries.delete(key);
    }
    return released;
  }

  get size(): number {
    return this.entries.size;
  }
}
