// MIT-licensed project file (not derived from DeepTutor sources).

import type { StreamEvent } from "@/features/chat/model/protocol";

import { encodeReaderAttachmentId, type ReaderAttachmentRef } from "./attachment-file";
import { citedLibraryName, encodeReaderBookId } from "./book-id";
import { CitationNavigation } from "./citation-navigation";
import type { ReaderTabTarget } from "./sidebar-url";

/** An absolute web address a `web` source row can open in a new tab. */
const WEB_URL = /^https?:\/\//i;

/** Where one citation marker leads, whichever surface handles it. */
export type CitationResolution =
  | { kind: "web"; href: string }
  | { kind: "book"; href: string; target: ReaderTabTarget };

/**
 * Resolves a turn's citation markers to one destination each.
 *
 * A row the backend numbered (`n`) answers to that number; a row from before
 * turn-global numbering answers to its position in the reference list, which
 * counts every source row the backend emitted — web results too. See
 * `orderedSources` for where the rows come from.
 *
 * The link's `href` and the click's destination both come from `resolve()`, so
 * a marker can never open one place and look like another.
 */
export class CitationResolver {
  private constructor(
    private readonly resolutions: ReadonlyMap<string, CitationResolution>,
    private readonly books: ReadonlyMap<string, ReaderTabTarget>,
  ) {}

  static fromEvents(
    events: readonly StreamEvent[] | null | undefined,
    options?: { explicitNumbersOnly?: boolean },
  ): CitationResolver {
    const resolutions = new Map<string, CitationResolution>();
    const books = new Map<string, ReaderTabTarget>();
    const rows = CitationResolver.orderedSources(events);
    // Numbers the backend already assigned. They name their row even when the
    // reader cannot open it, and a legacy row without `n` must never take one.
    const claimed = new Set<number>();
    for (const row of rows) {
      const n = CitationResolver.rowNumber(row);
      if (n !== null) claimed.add(n);
    }
    const used = new Set<number>();
    // Position among the rows the backend left unnumbered, in event order.
    // Numbered rows do not advance it.
    let position = 0;
    for (const row of rows) {
      let number = CitationResolver.rowNumber(row);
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
      const resolution = CitationResolver.resolutionFromRow(row);
      if (!resolution) continue;
      for (const key of CitationResolver.keysFor(number, resolution)) {
        resolutions.set(key, resolution);
        if (resolution.kind === "book") books.set(key, resolution.target);
      }
    }
    return new CitationResolver(resolutions, books);
  }

  /** The destination a marker names, or null when this turn does not name it. */
  resolve(id: string): CitationResolution | null {
    const key = String(id ?? "").trim();
    return key ? this.resolutions.get(key) ?? null : null;
  }

  /** The book-page targets only, keyed by marker. */
  bookTargets(): ReadonlyMap<string, ReaderTabTarget> {
    return this.books;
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
   * Not every row is numbered. Structured/JSON results, tools outside the marker allow-list, capabilities that keep
   * their own numbering, and the TypeScript-native engine emit rows without
   * `n`; those rows get no marker in the text. Older turns predate the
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
   * reducer already discards such a frame (`hasTurnEvent`,
   * `web/features/chat/ChatStateAdapter.tsx:830-842`, called at 1229), while
   * the trace is paged by `after_seq`, so each `seq` arrives once
   * (`ChatStateAdapter.tsx:2754-2770`). Different `seq`s are different
   * emissions, but a repeated unnumbered row is still the same source: a
   * later aggregate can re-list an earlier row, and counting it again would
   * pull every later marker up one. The other is a repeated `n`: a later
   * event that aggregates earlier rows repeats their numbers, and the first
   * copy is the one the backend numbered. Two rows inside one event stay
   * separate positions, as that event listed them twice.
   */
  private static orderedSources(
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
        if (CitationResolver.rowNumber(row) !== null) {
          rows.push(row);
          continue;
        }
        const identity = CitationResolver.identity(row);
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
   * `tm_fts` drops the chunk id but emits one row per chunk, each carrying the
   * page's `block_ids` (`deeptutor/services/rag/pipelines/tm_fts/pipeline.py`).
   * Several chunks can share a page, so the page alone cannot name them; the
   * sorted block ids distinguish them. Rows from pipelines without block ids
   * fall back to the page plus the start of the passage, and web rows to their
   * URL. Only a row with none of those uses a projection of its stable fields.
   */
  private static identity(row: unknown): string | null {
    if (!row || typeof row !== "object") return null;
    const source = row as Record<string, unknown>;
    const kbName = CitationResolver.text(source.kb_name);
    const documentKey = CitationResolver.documentKey(source);
    const scope = `${kbName}:${documentKey}`;
    const chunkId =
      CitationResolver.text(source.chunk_id) ||
      CitationResolver.text(source.chunkId);
    // A chunk id is unique within its document, so the document scopes it.
    if (chunkId) return `chunk:${scope}:${chunkId}`;
    const page =
      CitationResolver.pageNumber(source.page ?? source.page_number) ??
      CitationResolver.indexPageNumber(source.page_index);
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
      // `tm_fts` rows carry `snippet` rather than `content`; either is the
      // passage whose opening separates chunks that share a page.
      const passage =
        CitationResolver.text(source.content) ||
        CitationResolver.text(source.text) ||
        CitationResolver.text(source.snippet);
      return `page:${scope}:${page}:${passage.slice(0, 80)}`;
    }
    const url = CitationResolver.text(source.url);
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

  private static resolutionFromRow(row: unknown): CitationResolution | null {
    return (
      CitationResolver.webResolution(row) ??
      CitationResolver.attachmentResolution(row) ??
      CitationResolver.bookResolution(row)
    );
  }

  /** The turn-global number the backend put on this row, when it has one. */
  private static rowNumber(row: unknown): number | null {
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
  private static webResolution(row: unknown): CitationResolution | null {
    if (!row || typeof row !== "object") return null;
    const source = row as Record<string, unknown>;
    if (CitationResolver.text(source.type) !== "web") return null;
    const url = CitationResolver.text(source.url);
    if (!WEB_URL.test(url)) return null;
    return { kind: "web", href: url };
  }

  /**
   * A row the server marked as one of this conversation's own files
   * (`deeptutor/services/session/cited_attachments.py`). Only that mark
   * counts: a document key that merely looks like an attachment's opens
   * nothing. A file the server no longer has still opens the reader, which
   * then says that it was deleted.
   */
  private static attachmentResolution(row: unknown): CitationResolution | null {
    if (!row || typeof row !== "object") return null;
    const source = row as Record<string, unknown>;
    const mark = source.attachment;
    if (!mark || typeof mark !== "object") return null;
    const file = mark as Record<string, unknown>;
    const sessionId = CitationResolver.text(file.session_id);
    const attachmentId = CitationResolver.text(file.attachment_id);
    const filename =
      CitationResolver.text(file.filename) || CitationResolver.text(source.title);
    if (!filename) return null;
    const ref: ReaderAttachmentRef =
      file.missing === true
        ? { kind: "deleted", filename }
        : { kind: "file", sessionId, attachmentId, filename };
    if (ref.kind === "file" && (!sessionId || !attachmentId)) return null;
    const pageId = String(CitationResolver.pageNumber(source.page) ?? 1);
    const target: ReaderTabTarget = {
      bookId: encodeReaderAttachmentId(ref),
      pageId,
      citedPageId: pageId,
      label: filename,
    };
    return { kind: "book", href: CitationNavigation.readerRoute(target), target };
  }

  /**
   * A RAG row shaped by the retrieval pipeline —
   * `{type: "rag", kb_name, document_key, page, file_name, …}` — opens the
   * reader at its page. Rows without a decodable book and page are ignored:
   * they cannot address the native source-page route, and opening the wrong
   * book would be worse than leaving the citation as a reference-list entry.
   */
  private static bookResolution(row: unknown): CitationResolution | null {
    if (!row || typeof row !== "object") return null;
    const source = row as Record<string, unknown>;
    const kbName = CitationResolver.text(source.kb_name);
    const documentKey = CitationResolver.documentKey(source);
    const page =
      CitationResolver.pageNumber(source.page ?? source.page_number) ??
      CitationResolver.indexPageNumber(source.page_index);
    if (source.attachment || !kbName || !documentKey || !page) return null;
    const pageId = String(page);
    const target: ReaderTabTarget = {
      bookId: encodeReaderBookId(citedLibraryName(kbName), documentKey),
      pageId,
      citedPageId: pageId,
      label:
        CitationResolver.text(source.file_name) ||
        CitationResolver.text(source.title) ||
        documentKey,
    };
    return { kind: "book", href: CitationNavigation.readerRoute(target), target };
  }

  /**
   * Every marker form the answer may write for one numbered row: the bare
   * number, the `rag-`/`web-` prefix naming its kind, and the generic `src-`
   * and `code-`, which the display layer also treats as reference N
   * (`web/lib/markdown-display.ts:383`). No backend tool writes a prefix;
   * they stay accepted because the renderer keeps answering them.
   */
  private static keysFor(
    index: number,
    resolution: CitationResolution,
  ): string[] {
    return [
      String(index),
      `${resolution.kind === "web" ? "web" : "rag"}-${index}`,
      `src-${index}`,
      `code-${index}`,
    ];
  }

  private static text(value: unknown): string {
    return typeof value === "string" ? value.trim() : "";
  }

  /** The book a retrieval row belongs to, however the pipeline named it. */
  private static documentKey(source: Record<string, unknown>): string {
    return (
      CitationResolver.text(source.document_key) ||
      CitationResolver.text(source.documentKey) ||
      CitationResolver.text(source.source) ||
      CitationResolver.text(source.source_path) ||
      // Visual-evidence rows name the same path as `file_name`.
      CitationResolver.text(source.file_name)
    );
  }

  private static pageNumber(value: unknown): number | null {
    const number = typeof value === "number" ? value : Number(value);
    return Number.isSafeInteger(number) && number >= 1 ? number : null;
  }

  private static indexPageNumber(value: unknown): number | null {
    const number = typeof value === "number" ? value : Number(value);
    return Number.isSafeInteger(number) && number >= 0 ? number + 1 : null;
  }
}
