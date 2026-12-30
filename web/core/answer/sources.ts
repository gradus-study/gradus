// MIT-licensed project file (not derived from DeepTutor sources).
/** What the marks in an answer (`[1]`) refer to. */
import type { ReaderAttachmentRef } from "../reading/attachment-id";
import { citedLibraryName } from "../reading/book-id";
import type { StreamEvent } from "../turn/protocol";

/** Something that a mark in an answer refers to and that can be opened. */
export type Source =
  | { kind: "web"; url: string }
  /** `library` and `document` are for opening it and not for the student to read; show the `title`.
   *  Pages count from one. */
  | { kind: "book"; library: string; document: string; documentId?: string; page: number; title: string }
  /** A file that was sent in the conversation. */
  | { kind: "file"; attachment: ReaderAttachmentRef; page: number; title: string };

/** An absolute web address a `web` source row can open in a new tab. */
const WEB_URL = /^https?:\/\//i;

/**
 * The sources of a turn by the marks that name them.
 *
 * A row the backend numbered (`n`) answers to that number; a row from before
 * turn-global numbering answers to its position in the reference list, which
 * counts every source row the backend emitted — web results too. See
 * `orderedSources` for where the rows come from.
 */
export function sourcesOf(
  events: readonly StreamEvent[] | null | undefined,
  options?: { explicitNumbersOnly?: boolean },
): Record<string, Source> {
  const sources: Record<string, Source> = {};
  const rows = orderedSources(events);
  // Numbers the backend already assigned. They name their row even when the
  // reader cannot open it, and a legacy row without `n` must never take one.
  const claimed = new Set<number>();
  for (const row of rows) {
    const n = rowNumber(row);
    if (n !== null) claimed.add(n);
  }
  const used = new Set<number>();
  // Position among the rows the backend left unnumbered, in event order.
  // Numbered rows do not advance it.
  let position = 0;
  for (const row of rows) {
    let number = rowNumber(row);
    if (number !== null) {
      // A later event that repeats an earlier row repeats that row's `n`.
      // The first copy already owns the number, so the repeat adds none.
      if (used.has(number)) continue;
    } else {
      if (options?.explicitNumbersOnly) continue;
      // A turn recorded before turn-global numbering: a marker is a
      // position. Skip any number a numbered row already claims.
      position += 1;
      number = position;
      while (claimed.has(number) || used.has(number)) number += 1;
    }
    used.add(number);
    const source = sourceOf(row);
    if (!source) continue;
    for (const mark of marksFor(number, source)) sources[mark] = source;
  }
  return sources;
}

/**
 * The turn's rows in the order the backend numbered them.
 *
 * ## Where a marker's number comes from
 *
 * The chat loop numbers a turn once. `TurnCitationLedger`
 * (`deeptutor/agents/loop/citation_numbers.py`) assigns one contiguous
 * global range to each collected call, in listing order, at collect time,
 * and rewrites the call's own `[1..k]` markers in the model-visible text to
 * those global numbers. The same number rides on every `sources` row as
 * `SourceRow.n` (`deeptutor/api/contracts/turn_protocol.py`). Two tool
 * calls that each wrote a local `[1]` therefore arrive as rows `n=1` and
 * `n=2`, and the answer's `[1]` and `[2]` name them in turn order.
 *
 * Not every row is numbered. Structured/JSON results, tools outside the marker allow-list,
 * capabilities that keep their own numbering, and the TypeScript-native engine
 * emit rows without `n`; those rows get no marker in the text. Older turns predate the
 * ledger, so every row lacks `n` and a marker still names a position in the
 * reference list. That list is every unnumbered row in emission order: the
 * KB seed event first, then each tool's or stage's rows. A source repeated
 * by a later event keeps the position of its first emission, so the rows
 * after it never slide up. In a mixed turn, a row with `n` answers to that
 * number, and an unnumbered row counts only the unnumbered rows before it
 * in that list, then skips any number a numbered row claims, so the two
 * schemes never collide.
 *
 * ## The order the rows reach the app
 *
 * The rows arrive as `sources` events in the same listing order the ledger
 * numbered. The knowledge-base seed emits its rows in KB order before the
 * loop (`deeptutor/agents/loop/pipeline.py`, `_retrieve_kb_seed_block`);
 * the loop appends every dispatched tool's rows to `state.sources` in call
 * order (`deeptutor/agents/loop/loop_host.py`) and emits the combined list
 * once at the end (`deeptutor/agents/loop/agent_loop.py`). The two events
 * carry disjoint rows: the seed's rows are not part of `state.sources`, so
 * the final event does not repeat them. Other capabilities emit one event
 * per retrieval or publishing stage, also with their own rows. Because `n`
 * is assigned in listing order, event order does not decide the numbers of
 * new rows. Legacy rows carry no `n`, so the client numbers them over the
 * concatenation: seed rows, then tool rows, with a repeat of an earlier
 * row collapsed into its first position.
 *
 * ## Re-delivery
 *
 * Two rows are dropped. One is every row of an event the stream delivered
 * twice: the stream identifies an event by `turn_id` + `seq`, and the chat
 * reducer already discards such a frame (`hasTurnEvent` in
 * `core/turn/conversation-reducer.ts`), while the trace is paged by
 * `after_seq`, so each `seq` arrives once. Different `seq`s are different
 * emissions, but a repeated unnumbered row is still the same source: a
 * later aggregate can re-list an earlier row, and counting it again would
 * pull every later marker up one. The other is a repeated `n`: a later
 * event that aggregates earlier rows repeats their numbers, and the first
 * copy is the one the backend numbered. Two rows inside one event stay
 * separate positions, as that event listed them twice.
 */
function orderedSources(
  events: readonly StreamEvent[] | null | undefined,
): readonly unknown[] {
  const rows: unknown[] = [];
  const seenEvents = new Set<string>();
  // Unnumbered rows from every event, in emission order. A source first
  // listed by the KB seed keeps position one even when a later aggregate
  // repeats it, which is how the answer counted its markers.
  const unnumberedRows: unknown[] = [];
  const seenUnnumbered = new Set<string>();
  for (const event of events ?? []) {
    if (event.type !== "sources") continue;
    const turn = String(event.turn_id ?? "");
    const seq = Number(event.seq ?? 0);
    if (turn && Number.isSafeInteger(seq) && seq > 0) {
      const key = `${turn}:${seq}`;
      if (seenEvents.has(key)) continue;
      seenEvents.add(key);
    }
    const sources = event.metadata?.sources;
    if (!Array.isArray(sources)) continue;
    const repeated: string[] = [];
    for (const row of sources) {
      if (rowNumber(row) !== null) {
        rows.push(row);
        continue;
      }
      const identity = identityOf(row);
      if (identity !== null && seenUnnumbered.has(identity)) continue;
      unnumberedRows.push(row);
      if (identity !== null) repeated.push(identity);
    }
    // Scope repeats to earlier events: two rows in one event are two
    // positions in that event's own list.
    for (const identity of repeated) seenUnnumbered.add(identity);
  }
  return [...rows, ...unnumberedRows];
}

/**
 * The identity a source row keeps across emissions, so a later aggregate
 * that re-lists it does not add a second position.
 *
 * Neither emitter de-duplicates or renumbers rows. The seed event forwards
 * `result["sources"]` from its `rag` call; the loop event forwards
 * `state.sources`, which each dispatch extends with its tools' rows
 * (`deeptutor/agents/loop/loop_host.py`). The seed's rows stay out of
 * `state.sources`, so a chunk can legitimately arrive in both events.
 * `_rag_sources` (`deeptutor/tools/builtin/__init__.py`) forwards each
 * passage with the `chunk_id` its retrieval pipeline stamped on it — the id
 * the writer keys a source by (`deeptutor/adapters/tm_service/contracts.py`,
 * `RetrievalSourceItem`). A chunk read again keeps that id while its `score`
 * and `content` change, so neither field may take part in identity.
 *
 * `fulltext_index` drops the chunk id but emits one row per chunk, each carrying the
 * page's `block_ids` (`deeptutor/services/rag/pipelines/library_search/fulltext_index/pipeline.py`).
 * Several chunks can share a page, so the page alone cannot name them; the
 * sorted block ids distinguish them. Rows from pipelines without block ids
 * fall back to the page plus the start of the passage, and web rows to their
 * URL. Only a row with none of those uses a projection of its stable fields.
 */
function identityOf(row: unknown): string | null {
  if (!row || typeof row !== "object") return null;
  const source = row as Record<string, unknown>;
  const kbName = text(source.kb_name);
  const documentKey = documentOf(source);
  const scope = `${kbName}:${documentKey}`;
  const chunkId =
    text(source.chunk_id) ||
    text(source.chunkId);
  // A chunk id is unique within its document, so the document scopes it.
  if (chunkId) return `chunk:${scope}:${chunkId}`;
  const page =
    pageNumber(source.page ?? source.page_number) ??
    indexPageNumber(source.page_index);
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
      text(source.content) ||
      text(source.text) ||
      text(source.snippet);
    return `page:${scope}:${page}:${passage.slice(0, 80)}`;
  }
  const url = text(source.url);
  if (url) return `url:${url}`;
  try {
    // A row with no chunk, page or URL must still be stable: retrieval
    // re-runs change the score, rank, alignment and timestamps of the same
    // source, and including them would number it again. Project only the
    // fields that name the source, in a fixed order.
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

function sourceOf(row: unknown): Source | null {
  if (!row || typeof row !== "object") return null;
  const fields = row as Record<string, unknown>;
  return webSource(fields) ?? fileSource(fields) ?? bookSource(fields);
}

/** The turn-global number the backend put on this row, when it has one. */
function rowNumber(row: unknown): number | null {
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
}

/**
 * A row typed `web` with an absolute `http(s)` address opens in a browser
 * tab. A RAG row also carries a URL (its source-page preview), and opening
 * that in a browser tab instead of the reader would be the wrong
 * destination, so only the `web` type qualifies.
 */
function webSource(row: Record<string, unknown>): Source | null {
  if (text(row.type) !== "web") return null;
  const url = text(row.url);
  return WEB_URL.test(url) ? { kind: "web", url } : null;
}

/**
 * A row the server marked as one of this conversation's own files
 * (`deeptutor/services/session/cited_attachments.py`). Only that mark
 * counts: a document key that merely looks like an attachment's opens
 * nothing. A file the server no longer has still opens the reader, which
 * then says that it was deleted.
 */
function fileSource(row: Record<string, unknown>): Source | null {
  const mark = row.attachment;
  if (!mark || typeof mark !== "object") return null;
  const file = mark as Record<string, unknown>;
  const sessionId = text(file.session_id);
  const attachmentId = text(file.attachment_id);
  const filename = text(file.filename) || text(row.title);
  if (!filename) return null;
  const isDeleted = file.missing === true;
  if (!isDeleted && (!sessionId || !attachmentId)) return null;
  return {
    kind: "file",
    attachment: isDeleted
      ? { kind: "deleted", filename }
      : { kind: "file", sessionId, attachmentId, filename },
    page: pageNumber(row.page) ?? 1,
    title: filename,
  };
}

/**
 * A RAG row shaped by the retrieval pipeline —
 * `{type: "rag", kb_name, document_key, page, file_name, …}` — opens the
 * reader at its page. Rows without a decodable book and page are ignored:
 * they cannot address the native source-page route, and opening the wrong
 * book would be worse than leaving the citation as a reference-list entry.
 */
function bookSource(row: Record<string, unknown>): Source | null {
  const library = citedLibraryName(text(row.kb_name)).trim();
  const document = documentOf(row);
  const documentId = text(row.document_id) || text(row.documentId);
  const page =
    pageNumber(row.page ?? row.page_number) ?? indexPageNumber(row.page_index);
  if (row.attachment || !library || !document || !page) return null;
  return {
    kind: "book",
    library,
    document,
    ...(documentId ? { documentId } : {}),
    page,
    title: text(row.file_name) || text(row.title) || document,
  };
}

/**
 * Every marker form the answer may write for one numbered row: the bare
 * number, the `rag-`/`web-` prefix naming its kind, and the generic `src-`
 * and `code-`, which the display layer also treats as reference N
 * (`markdown-display.ts`). No backend tool writes a prefix;
 * they stay accepted because the renderer keeps answering them.
 */
function marksFor(number: number, source: Source): string[] {
  return [
    String(number),
    `${source.kind === "web" ? "web" : "rag"}-${number}`,
    `src-${number}`,
    `code-${number}`,
  ];
}

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

/** The book a retrieval row belongs to, however the pipeline named it. */
function documentOf(source: Record<string, unknown>): string {
  return (
    text(source.document_key) ||
    text(source.documentKey) ||
    text(source.source) ||
    text(source.source_path) ||
    // Visual-evidence rows name the same path as `file_name`.
    text(source.file_name)
  );
}

function pageNumber(value: unknown): number | null {
  const number = typeof value === "number" ? value : Number(value);
  return Number.isSafeInteger(number) && number >= 1 ? number : null;
}

function indexPageNumber(value: unknown): number | null {
  const number = typeof value === "number" ? value : Number(value);
  return Number.isSafeInteger(number) && number >= 0 ? number + 1 : null;
}
