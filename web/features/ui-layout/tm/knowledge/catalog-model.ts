// MIT-licensed project file (not derived from DeepTutor sources).

import { encodeReaderBookId, readerLibraryName } from "@/lib/reader/book-id";

import type { CatalogQueueStatus, OcrQueueState } from "./ocr-queue-types";

/**
 * The book catalogue as the page needs it: tabs, rows, details and
 * permissions. The API response is normalised once, here; components only
 * render this model. The fields the page must never show — a file path, an
 * OCR error, an attempt count, an upload reference or a task id — are not
 * carried into the model at all.
 */

export type CatalogSource = "admin" | "user";
export type OcrState =
  | "queued"
  | "running"
  | "failed"
  | "partial"
  | "done"
  | "excluded";

export interface CatalogOcr {
  state: OcrState;
  gapPages: number;
}

export interface CatalogLibrary {
  kbId: string;
  name: string;
  source: CatalogSource;
  readOnly: boolean;
  available: boolean;
  bookCount: number;
  ocr: {
    done: number;
    partial: number;
    queued: number;
    running: number;
    failed: number;
  };
}

export interface CatalogBook {
  bookId: string;
  kbId: string;
  kbName: string;
  kbSource: CatalogSource;
  documentKey: string | null;
  fileName: string;
  /** The file's digest when the catalogue carries one; null otherwise. */
  sha256: string | null;
  title: string;
  displayLabel: string | null;
  subtitle: string | null;
  authors: string[];
  authorsEtAl: boolean;
  translators: string[];
  edition: string | null;
  year: number | string | null;
  publisher: string | null;
  isbn: string | null;
  kind: string;
  discipline: string;
  pageCount: number | null;
  ocr: CatalogOcr;
  indexed: boolean | null;
  /** Stored without searchable text, such as a scan; it can still be opened. */
  textless?: boolean;
  /** Stored, but a running task still has to read it. */
  processing?: boolean;
}

export interface CatalogFacet {
  value: string;
  count: number;
}

export type LibraryStatus = "failed" | "pending" | "none";

export interface LibraryTab {
  /** `null` is the "all libraries" tab. */
  id: string | null;
  slug: string;
  name: string | null;
  count: number;
  status: LibraryStatus;
  unavailable: boolean;
  source: CatalogSource | null;
  library: CatalogLibrary | null;
}

interface RawRecord {
  [key: string]: unknown;
}

export interface CatalogResponsePayload {
  total?: unknown;
  offset?: unknown;
  limit?: unknown;
  items?: unknown;
  libraries?: unknown;
  disciplines?: unknown;
  /**
   * Added by the browser client, not read from the body: the server clock
   * taken from the response `Date` header in epoch milliseconds. The
   * catalogue is stamped with it so a queue row's age is judged on the
   * server's clock, never the browser's.
   */
  serverAt?: unknown;
}

export class CatalogQuery {
  readonly kbId: string | null;
  readonly search: string;
  readonly discipline: string | null;
  readonly offset: number;
  readonly limit: number;

  constructor(
    init: {
      kbId?: string | null;
      search?: string;
      discipline?: string | null;
      offset?: number;
      limit?: number;
    } = {},
  ) {
    this.kbId = init.kbId?.trim() || null;
    this.search = init.search?.trim() ?? "";
    this.discipline = init.discipline?.trim() || null;
    this.offset = Math.max(0, Math.trunc(init.offset ?? 0));
    this.limit = Math.min(200, Math.max(1, Math.trunc(init.limit ?? 50)));
  }

  withTab(kbId: string | null): CatalogQuery {
    return new CatalogQuery({ ...this.fields(), kbId, offset: 0 });
  }

  withSearch(search: string): CatalogQuery {
    return new CatalogQuery({ ...this.fields(), search, offset: 0 });
  }

  withDiscipline(discipline: string | null): CatalogQuery {
    return new CatalogQuery({ ...this.fields(), discipline, offset: 0 });
  }

  withOffset(offset: number): CatalogQuery {
    return new CatalogQuery({ ...this.fields(), offset });
  }

  withLimit(limit: number): CatalogQuery {
    return new CatalogQuery({ ...this.fields(), limit });
  }

  /** The query parameters the catalogue endpoint reads. `sort` is left to the server. */
  params(): URLSearchParams {
    const params = new URLSearchParams();
    if (this.kbId) params.set("kb", this.kbId);
    if (this.search) params.set("q", this.search);
    if (this.discipline) params.set("discipline", this.discipline);
    if (this.offset > 0) params.set("offset", String(this.offset));
    params.set("limit", String(this.limit));
    return params;
  }

  private fields() {
    return {
      kbId: this.kbId,
      search: this.search,
      discipline: this.discipline,
      offset: this.offset,
      limit: this.limit,
    };
  }
}

const UNREADABLE_LABEL = "The AI cannot read this file";

type BadgeState = OcrState | "textless" | "unreadable" | "processing";

export class OcrBadge {
  readonly state: BadgeState;
  readonly gapPages: number;

  constructor(state: BadgeState, gapPages = 0) {
    this.state = state;
    this.gapPages = Math.max(0, gapPages);
  }

  static from(status: CatalogOcr | null | undefined): OcrBadge {
    return new OcrBadge(status?.state ?? "done", status?.gapPages ?? 0);
  }

  get labelKey(): string {
    switch (this.state) {
      case "queued":
      case "running":
        return "Recognising";
      case "processing":
        return "Processing";
      case "failed":
        return "Recognition failed";
      case "partial":
        // A known gap count is the clearer sentence; without one, the plain
        // statement still says what happened.
        return this.gapPages > 0
          ? "{{count}} pages not recognised"
          : "Some pages not recognised";
      case "excluded":
        return "Excluded";
      case "textless":
      case "unreadable":
        return UNREADABLE_LABEL;
      default:
        return "Recognised";
    }
  }

  /** The plural count `labelKey` needs, when this state has a known one. */
  get labelCount(): number | undefined {
    return this.state === "partial" && this.gapPages > 0
      ? this.gapPages
      : undefined;
  }

  get tone(): "muted" | "active" | "warning" | "failed" {
    switch (this.state) {
      case "queued":
      case "running":
      case "processing":
        return "active";
      case "partial":
      case "textless":
      case "unreadable":
        return "warning";
      case "failed":
        return "failed";
      default:
        return "muted";
    }
  }

  /**
   * Whether the reader needs to hear about recognition at all. A normally
   * recognised book says nothing; a failed, partial or still-running one
   * does. `excluded` keeps a book out of retrieval only, so it stays quiet.
   */
  get abnormal(): boolean {
    return (
      this.state === "queued" ||
      this.state === "running" ||
      this.state === "failed" ||
      this.state === "partial"
    );
  }

  /** One plain sentence for the detail; the list shows the label alone. */
  get explanationKey(): string | null {
    switch (this.state) {
      case "queued":
      case "running":
        return "Recognition is still running. Text search may be incomplete until it finishes.";
      case "failed":
        return "Text recognition failed, so this book can't be opened.";
      case "partial":
        return "Some pages weren't recognised; their text may be missing.";
      default:
        return null;
    }
  }

  /** A library tab shows a dot while work is still queued or running. */
  get pending(): boolean {
    return this.state === "queued" || this.state === "running";
  }
}

/** Author values that stand for a missing name, not a person. */
const PLACEHOLDER_AUTHOR_NAMES = new Set([
  "unknown",
  "未知",
  "佚名",
  "n/a",
  "na",
  "none",
  "-",
  "—",
]);

/**
 * A book's author line. Catalogue records may say "unknown" instead of
 * naming anyone; that is no author, so the row and the detail leave the
 * segment out instead of printing a placeholder.
 */
export class BookAuthors {
  private readonly names: string[];
  private readonly etAl: boolean;

  constructor(book: Pick<CatalogBook, "authors" | "authorsEtAl">) {
    this.names = book.authors.filter((name) => !BookAuthors.unknown(name));
    this.etAl = book.authorsEtAl && this.names.length > 0;
  }

  label(etAlLabel = "et al."): string | null {
    if (!this.names.length) return null;
    return `${this.names.join(", ")}${this.etAl ? ` ${etAlLabel}` : ""}`;
  }

  private static unknown(name: string): boolean {
    const text = name.trim().toLowerCase();
    return !text || PLACEHOLDER_AUTHOR_NAMES.has(text);
  }
}

/**
 * One book as the catalogue shows it. The list row and the detail panel read
 * the same fields, so the author and subject rules cannot drift apart.
 */
export class CatalogBookRow {
  readonly book: CatalogBook;
  readonly title: string;
  readonly authorsLabel: string | null;
  /** The subject, or "" when the catalogue has no subject for the book. */
  readonly subject: string;
  /** The library name, only in the all-libraries view. */
  readonly kbName: string | null;
  /**
   * The book's recognition state as the catalogue reports it, always present.
   * The detail reads this for the explanation, which stays available even
   * when the chip itself is the queue's.
   */
  readonly recognition: OcrBadge;
  /**
   * The book's own recognition chip; null for a normally recognised book and
   * for an OCR-progress state the queue chip already states.
   */
  readonly status: OcrBadge | null;
  /**
   * The incremental queue row joined to this book, when the library has one.
   * A queue row describing the same OCR progress wins the chip, so the state
   * is never said twice; a non-progress book state stays beside it.
   */
  readonly queueStatus: CatalogQueueStatus | null;
  /**
   * The newest matching queue row's state, even when that row has no chip to
   * show. An ingested row with nothing to say still settles a stale running
   * or failed catalogue state.
   */
  readonly queueState: OcrQueueState | null;
  /** A just-uploaded file the catalogue has not listed yet. */
  readonly pendingUpload: boolean;

  constructor(
    book: CatalogBook,
    options: {
      allTab: boolean;
      etAlLabel?: string;
      queue?: CatalogQueueStatus | null;
      queueState?: OcrQueueState | null;
      pendingUpload?: boolean;
    },
  ) {
    this.book = book;
    this.title =
      book.displayLabel?.trim() || book.title.trim() || book.fileName;
    this.authorsLabel = new BookAuthors(book).label(options.etAlLabel);
    this.subject = CatalogBookRow.subjectOf(book.discipline);
    this.kbName = options.allTab ? book.kbName || null : null;
    this.queueStatus = options.queue ?? null;
    this.queueState = options.queueState ?? this.queueStatus?.state ?? null;
    this.pendingUpload = options.pendingUpload === true;
    this.recognition = OcrBadge.from(book.ocr);
    if (book.textless && !this.recognising) {
      // "Failed" would sound as if the file were lost.
      const failed = this.queueState
        ? this.queueState === "failed_or_manual"
        : book.ocr.state === "failed";
      this.recognition = new OcrBadge(failed ? "unreadable" : "textless");
      if (this.queueStatus?.failed) {
        this.queueStatus = {
          ...this.queueStatus,
          labelKey: UNREADABLE_LABEL,
          explanationKey: null,
          error: null,
          tone: "warning",
        };
      }
      this.status = this.queueStatus?.failed ? null : this.recognition;
      return;
    }
    if (book.processing && !this.queueStatus && !this.recognition.abnormal) {
      this.status = new OcrBadge("processing");
      return;
    }
    this.status =
      this.recognition.abnormal &&
      !CatalogBookRow.queueSpeaksFor(
        this.recognition,
        this.queueStatus,
        this.queueState,
      )
        ? this.recognition
        : null;
  }

  private get recognising(): boolean {
    const state = this.queueState ?? this.recognition.state;
    return state === "queued" || state === "ocr_running" || state === "running";
  }

  /**
   * Whether the queue chip already carries this book's OCR progress. Queued,
   * running, failed and ingested are one state said once, and the queue row
   * is the newer word on it. An ingested row may have no chip of its own;
   * it still settles a catalogue row the server has not caught up with yet.
   * Partial content and the review entry are
   * different facts, so a partial book keeps its badge beside the queue chip.
   */
  private static queueSpeaksFor(
    recognition: OcrBadge,
    queue: CatalogQueueStatus | null,
    queueState: OcrQueueState | null,
  ): boolean {
    if (queue?.hidden) return false;
    const state = queue?.state ?? queueState;
    if (!state) return false;
    if (
      state !== "queued" &&
      state !== "ocr_running" &&
      state !== "failed_or_manual" &&
      state !== "ingested"
    ) {
      return false;
    }
    return (
      recognition.state === "queued" ||
      recognition.state === "running" ||
      recognition.state === "failed"
    );
  }

  /**
   * Whether the newest queue row has the last word on a catalogue state the
   * queue has moved past. The detail uses this to keep a stale failure
   * sentence from sitting beside an ingested row.
   */
  get queueCoversRecognition(): boolean {
    return CatalogBookRow.queueSpeaksFor(
      this.recognition,
      this.queueStatus,
      this.queueState,
    );
  }

  private static subjectOf(discipline: string): string {
    const text = discipline.trim();
    return text.toLowerCase() === "unknown" ? "" : text;
  }

  /**
   * Whether the queue's gap entry and the book's partial badge are one fact:
   * one chip then carries both the count and the review entry, so the book
   * never says the same thing twice.
   */
  get mergesGapReview(): boolean {
    return (
      this.recognition.state === "partial" &&
      this.queueStatus?.state === "ingested" &&
      this.queueStatus.gapReview
    );
  }

  /** Pages not recognised for the merged chip: the newest known count. */
  get gapPageCount(): number {
    const queue = this.queueStatus;
    const fromQueue =
      queue?.state === "ingested" && queue.gapReview ? queue.gapPages : 0;
    return Math.max(fromQueue, this.recognition.gapPages);
  }
}

/** One line of the collapsed bibliographic block. */
export interface CatalogDetailField {
  labelKey: string;
  value: string;
}

/**
 * The detail's 书目信息 block: subject, publisher, year, ISBN, page count,
 * library and translator, in that order. The subject arrives as its already
 * localised label; empty values are dropped here so the component never has
 * to render a dash placeholder.
 */
export class BookBibliography {
  readonly fields: CatalogDetailField[];
  /**
   * Quiet state markers for this block only: a book the catalogue has not
   * indexed, and one the library keeps out of retrieval. The list rows
   * deliberately do not show them.
   */
  readonly markers: string[];

  constructor(book: CatalogBook, libraryName: string, subject = "") {
    this.fields = [
      { labelKey: "Discipline", value: subject },
      { labelKey: "Publisher", value: book.publisher ?? "" },
      { labelKey: "Year", value: BookBibliography.yearText(book.year) },
      {
        labelKey: "ISBN",
        value: book.isbn ?? "",
      },
      {
        labelKey: "Pages",
        value: book.pageCount !== null ? String(book.pageCount) : "",
      },
      { labelKey: "Knowledge base", value: libraryName },
      { labelKey: "Translators", value: book.translators.join(", ") },
    ]
      .map((field) => ({ ...field, value: field.value.trim() }))
      .filter((field) => field.value.length > 0);
    this.markers = [
      book.indexed === false ? "Not indexed" : null,
      book.ocr.state === "excluded" ? "Excluded from search" : null,
    ].filter((key): key is string => key !== null);
  }

  private static yearText(value: number | string | null): string {
    if (typeof value === "number" && Number.isFinite(value)) {
      return String(value);
    }
    return typeof value === "string" ? value.trim() : "";
  }
}

export class LibraryPermissions {
  readonly library: CatalogLibrary | null;
  readonly isAdmin: boolean;

  constructor(library: CatalogLibrary | null, isAdmin: boolean) {
    this.library = library;
    this.isAdmin = isAdmin;
  }

  get canUpload(): boolean {
    return this.availableWritableLibrary() !== null;
  }

  get canManageLibrary(): boolean {
    return this.availableWritableLibrary() !== null;
  }

  /** Write access to somebody else's library does not extend to deleting it. */
  get canDeleteLibrary(): boolean {
    const library = this.availableWritableLibrary();
    return library !== null && (this.isAdmin || library.source === "user");
  }

  get canToggleVisibility(): boolean {
    return Boolean(
      this.isAdmin &&
        this.library?.kbId.startsWith("admin:kb:") &&
        this.library.available,
    );
  }

  canDeleteBook(book: Pick<CatalogBook, "documentKey">): boolean {
    return this.canManageLibrary && book.documentKey !== null;
  }

  /**
   * Whether the catalogue may offer the book's "Read" entry.
   *
   * The reader needs a stored document to address. The page count only rules
   * a book out: libraries built before the incremental OCR pipeline record no
   * count (the count lived only in that pipeline's work directory), so an
   * unknown count must not hide a book whose recognition is done; the reader
   * derives the count itself. Only an explicit zero means there is nothing to
   * open. A book that is not in the library yet (`document_key` null), whose
   * recognition failed, or that is still queued/running has nothing readable,
   * unless the library stored the file itself before that.
   * The rule lives here so the list, the detail and any future entry point
   * cannot disagree about it.
   */
  canReadBook(
    book: Pick<CatalogBook, "documentKey" | "ocr" | "pageCount" | "textless">,
  ): boolean {
    if (!book.documentKey) return false;
    if (book.textless) return true;
    if (
      book.ocr.state === "failed" ||
      book.ocr.state === "queued" ||
      book.ocr.state === "running"
    ) {
      return false;
    }
    return book.pageCount === null || book.pageCount > 0;
  }

  /** The reader route id (`kb1.…`) for a readable book, or null. */
  readerBookId(
    book: Pick<
      CatalogBook,
      | "documentKey"
      | "ocr"
      | "pageCount"
      | "textless"
      | "kbId"
      | "kbName"
      | "kbSource"
    >,
  ): string | null {
    if (!this.canReadBook(book) || !book.documentKey) return null;
    const kbName =
      readerLibraryName(book).trim() || this.library?.name.trim() || "";
    if (!kbName) return null;
    try {
      return encodeReaderBookId(kbName, book.documentKey);
    } catch {
      return null;
    }
  }

  static writableLibraries(
    libraries: readonly CatalogLibrary[],
    isAdmin: boolean,
  ): CatalogLibrary[] {
    return libraries.filter(
      (library) => new LibraryPermissions(library, isAdmin).canUpload,
    );
  }

  private availableWritableLibrary(): CatalogLibrary | null {
    const library = this.library;
    return library && library.available && !library.readOnly ? library : null;
  }
}

export class KnowledgeCatalog {
  readonly items: CatalogBook[];
  readonly libraries: CatalogLibrary[];
  readonly disciplines: CatalogFacet[];
  readonly total: number;
  readonly offset: number;
  readonly limit: number;
  readonly isAdmin: boolean;
  /**
   * Whether one response covered its whole result set. A merged, page-by-page
   * catalogue is never complete: its items and total came from different
   * moments, so it cannot prove that an omitted book is gone.
   */
  readonly complete: boolean;
  /**
   * When this page of the catalogue was read, in epoch milliseconds. The
   * book list uses it to tell a queue row the catalogue is too old to list
   * from one the catalogue's page simply has not reached yet.
   */
  readonly snapshotAt: number;

  constructor(
    items: CatalogBook[],
    libraries: CatalogLibrary[],
    disciplines: CatalogFacet[],
    total: number,
    offset: number,
    limit: number,
    isAdmin: boolean,
    snapshotAt = Date.now(),
    complete = false,
  ) {
    this.items = items;
    this.libraries = libraries;
    this.disciplines = disciplines;
    this.total = Math.max(0, total);
    this.offset = Math.max(0, offset);
    this.limit = Math.max(1, limit);
    this.isAdmin = isAdmin;
    this.snapshotAt = snapshotAt;
    this.complete = complete;
  }

  static fromResponse(
    raw: CatalogResponsePayload,
    options: { isAdmin: boolean; snapshotAt?: number },
  ): KnowledgeCatalog {
    const libraries = KnowledgeCatalog.records(raw.libraries)
      .map((record) => KnowledgeCatalog.libraryFrom(record))
      .filter((library): library is CatalogLibrary => library !== null);
    const items = KnowledgeCatalog.records(raw.items)
      .map((record) => KnowledgeCatalog.bookFrom(record))
      .filter((book): book is CatalogBook => book !== null);
    const disciplines: CatalogFacet[] = KnowledgeCatalog.records(raw.disciplines)
      .map((record) => ({
        value: KnowledgeCatalog.text(record.value),
        count: KnowledgeCatalog.count(record.count),
      }))
      .filter((facet) => facet.value.length > 0 && facet.count > 0);
    const offset = KnowledgeCatalog.count(raw.offset);
    const total = KnowledgeCatalog.count(raw.total);
    return new KnowledgeCatalog(
      items,
      libraries,
      disciplines,
      total,
      offset,
      KnowledgeCatalog.count(raw.limit) || 50,
      options.isAdmin,
      options.snapshotAt ??
        (typeof raw.serverAt === "number" && Number.isFinite(raw.serverAt)
          ? raw.serverAt
          : Date.now()),
      offset === 0 && items.length >= total,
    );
  }

  /** The same page with the files marked that `names` lists for their library. */
  withTextless(
    names: ReadonlyMap<string, ReadonlySet<string>>,
  ): KnowledgeCatalog {
    return this.marked(names, { textless: true });
  }

  /** The books among `names` (document keys by library) marked as still being read. */
  withProcessing(
    names: ReadonlyMap<string, ReadonlySet<string>>,
  ): KnowledgeCatalog {
    return this.marked(names, { processing: true });
  }

  /** Whether a book of this page is still being read. */
  get processing(): boolean {
    return this.items.some((book) => book.processing === true);
  }

  private marked(
    names: ReadonlyMap<string, ReadonlySet<string>>,
    mark: Pick<CatalogBook, "textless" | "processing">,
  ): KnowledgeCatalog {
    const named = (book: CatalogBook) =>
      book.documentKey !== null &&
      names.get(book.kbId)?.has(book.documentKey) === true;
    if (!this.items.some(named)) return this;
    return new KnowledgeCatalog(
      this.items.map((book) => (named(book) ? { ...book, ...mark } : book)),
      this.libraries,
      this.disciplines,
      this.total,
      this.offset,
      this.limit,
      this.isAdmin,
      this.snapshotAt,
      this.complete,
    );
  }

  /** "All libraries", then the caller's own libraries, then the shared ones. */
  tabs(): LibraryTab[] {
    const visible = this.libraries.filter(
      (library) => this.isAdmin || library.available,
    );
    const own = visible.filter((library) => library.source === "user");
    const shared = visible.filter((library) => library.source === "admin");
    const allTab = KnowledgeCatalog.tabFor(null, null, this.bookTotal(visible));
    return [allTab, ...[...own, ...shared].map((library) => KnowledgeCatalog.tabFor(library, library.kbId, library.bookCount))];
  }

  rows(options: { allTab: boolean; etAlLabel?: string }): CatalogBookRow[] {
    return this.items.map((book) => new CatalogBookRow(book, options));
  }

  facets(): CatalogFacet[] {
    return this.disciplines.filter((facet) => facet.count > 0);
  }

  library(kbId: string | null): CatalogLibrary | null {
    if (!kbId) return null;
    return this.libraries.find((library) => library.kbId === kbId) ?? null;
  }

  /**
   * The libraries whose OCR queue the page reads: the library on screen
   * first, then every other library whose tab or detail has been shown. The
   * server joins queue rows for every library, so a library joins once its
   * tab or detail is shown and every shown library stays readable after the
   * page moves on. A page with many libraries therefore still opens with one
   * queue request, not one per library.
   */
  ocrQueueLibraries(
    activeKbId: string | null,
    shownKbIds: readonly string[] = [],
  ): CatalogLibrary[] {
    const picked: CatalogLibrary[] = [];
    const seen = new Set<string>();
    for (const kbId of [activeKbId, ...shownKbIds]) {
      const library = kbId ? this.library(kbId) : null;
      if (!library || seen.has(library.kbId)) continue;
      seen.add(library.kbId);
      picked.push(library);
    }
    return picked;
  }

  /**
   * The libraries among `kbIds` whose catalogue still reports queued or
   * running recognition: the library aggregate, or a row on this page. The
   * page polls their OCR queues, so work the queue index has not listed yet
   * is still discovered on the next tick.
   */
  ocrPendingKbIds(kbIds: readonly string[]): string[] {
    const wanted = new Set(kbIds);
    const pending = new Set<string>();
    for (const library of this.libraries) {
      if (!wanted.has(library.kbId)) continue;
      if (library.ocr.queued > 0 || library.ocr.running > 0) {
        pending.add(library.kbId);
      }
    }
    for (const book of this.items) {
      if (!wanted.has(book.kbId)) continue;
      if (book.ocr.state === "queued" || book.ocr.state === "running") {
        pending.add(book.kbId);
      }
    }
    return [...pending];
  }

  /**
   * The libraries where the catalogue has not caught up with the queue: a
   * book the catalogue still calls running or failed whose newest queue row
   * is already ingested. Their tabs are kept in the poll until the catalogue
   * agrees, so a stale word never becomes final just because the queue went
   * quiet.
   */
  ocrUnsettledKbIds(
    kbIds: readonly string[],
    queueState: (kbId: string, book: CatalogBook) => OcrQueueState | null,
  ): string[] {
    const wanted = new Set(kbIds);
    const unsettled = new Set<string>();
    for (const book of this.items) {
      if (!wanted.has(book.kbId)) continue;
      if (book.ocr.state !== "running" && book.ocr.state !== "failed") {
        continue;
      }
      if (queueState(book.kbId, book) === "ingested") {
        unsettled.add(book.kbId);
      }
    }
    return [...unsettled];
  }

  book(bookId: string | null): CatalogBook | null {
    if (!bookId) return null;
    return this.items.find((book) => book.bookId === bookId) ?? null;
  }

  /** A saved `/knowledge-bases/<name>` link: an id first, then a name, own libraries first. */
  resolveLegacy(reference: string | null): CatalogLibrary | null {
    const value = reference?.trim();
    if (!value) return null;
    const exact = this.libraries.find((library) => library.kbId === value);
    if (exact) return exact;
    const byName = this.libraries.filter((library) => library.name === value);
    return (
      byName.find((library) => library.source === "user") ?? byName[0] ?? null
    );
  }

  appended(page: KnowledgeCatalog): KnowledgeCatalog {
    const seen = new Set(this.items.map((book) => book.bookId));
    const items = [
      ...this.items,
      ...page.items.filter((book) => !seen.has(book.bookId)),
    ];
    // The merged list still starts at the first page's offset, but it is not
    // one snapshot: `complete` records that distinction instead of offset.
    return new KnowledgeCatalog(
      items,
      page.libraries.length ? page.libraries : this.libraries,
      page.disciplines.length ? page.disciplines : this.disciplines,
      page.total,
      this.offset,
      this.limit,
      this.isAdmin,
      Math.max(this.snapshotAt, page.snapshotAt),
      false,
    );
  }

  private bookTotal(libraries: readonly CatalogLibrary[]): number {
    return libraries.reduce((sum, library) => sum + library.bookCount, 0);
  }

  private static tabFor(
    library: CatalogLibrary | null,
    id: string | null,
    count: number,
  ): LibraryTab {
    return {
      id,
      // The qualified id is unique, but it is not safe to paste into an HTML
      // id or an aria-controls token list. Encoding keeps every character
      // instead of dropping a whole non-Latin name to one "-", which made two
      // libraries such as "user:kb:我的资料" and "user:kb:课堂笔记" share the
      // slug "user-kb-".
      slug: id ? encodeURIComponent(id) : "all",
      name: library?.name ?? null,
      count,
      status: KnowledgeCatalog.statusFor(library),
      unavailable: library ? !library.available : false,
      source: library?.source ?? null,
      library,
    };
  }

  private static statusFor(library: CatalogLibrary | null): LibraryStatus {
    if (!library) return "none";
    if (library.ocr.failed > 0) return "failed";
    if (library.ocr.queued + library.ocr.running + library.ocr.partial > 0) {
      return "pending";
    }
    return "none";
  }

  private static libraryFrom(record: RawRecord): CatalogLibrary | null {
    const kbId = KnowledgeCatalog.text(record.kb_id);
    const name = KnowledgeCatalog.text(record.name);
    if (!kbId || !name) return null;
    const ocr = KnowledgeCatalog.record(record.ocr);
    return {
      kbId,
      name,
      source: record.source === "user" ? "user" : "admin",
      readOnly: record.read_only === true,
      available: record.available !== false,
      bookCount: KnowledgeCatalog.count(record.book_count),
      ocr: {
        done: KnowledgeCatalog.count(ocr.done),
        partial: KnowledgeCatalog.count(ocr.partial),
        queued: KnowledgeCatalog.count(ocr.queued),
        running: KnowledgeCatalog.count(ocr.running),
        failed: KnowledgeCatalog.count(ocr.failed),
      },
    };
  }

  private static bookFrom(record: RawRecord): CatalogBook | null {
    const bookId = KnowledgeCatalog.text(record.book_id);
    const kbId = KnowledgeCatalog.text(record.kb_id);
    if (!bookId || !kbId) return null;
    const ocr = KnowledgeCatalog.record(record.ocr);
    return {
      bookId,
      kbId,
      kbName: KnowledgeCatalog.text(record.kb_name),
      kbSource: record.kb_source === "user" ? "user" : "admin",
      documentKey: KnowledgeCatalog.nullableText(record.document_key),
      fileName: KnowledgeCatalog.text(record.file_name),
      sha256: KnowledgeCatalog.nullableText(record.sha256),
      title: KnowledgeCatalog.text(record.title),
      displayLabel: KnowledgeCatalog.nullableText(record.display_label),
      subtitle: KnowledgeCatalog.nullableText(record.subtitle),
      authors: KnowledgeCatalog.strings(record.authors),
      authorsEtAl: record.authors_et_al === true,
      translators: KnowledgeCatalog.strings(record.translators),
      edition: KnowledgeCatalog.nullableText(record.edition),
      year:
        typeof record.year === "number" || typeof record.year === "string"
          ? record.year
          : null,
      publisher: KnowledgeCatalog.nullableText(record.publisher),
      isbn: KnowledgeCatalog.nullableText(record.isbn),
      kind: KnowledgeCatalog.text(record.kind) || "unknown",
      discipline: KnowledgeCatalog.text(record.discipline) || "unknown",
      pageCount:
        typeof record.page_count === "number" ? record.page_count : null,
      ocr: {
        state: KnowledgeCatalog.ocrState(ocr.state),
        gapPages: Array.isArray(ocr.gap_pages) ? ocr.gap_pages.length : 0,
      },
      indexed:
        typeof record.indexed === "boolean" ? record.indexed : null,
    };
  }

  private static record(value: unknown): RawRecord {
    return value && typeof value === "object" ? (value as RawRecord) : {};
  }

  private static records(value: unknown): RawRecord[] {
    return Array.isArray(value)
      ? value.filter(
          (entry): entry is RawRecord =>
            Boolean(entry && typeof entry === "object"),
        )
      : [];
  }

  private static strings(value: unknown): string[] {
    return Array.isArray(value)
      ? value
          .filter((entry): entry is string => typeof entry === "string")
          .map((entry) => entry.trim())
          .filter(Boolean)
      : [];
  }

  private static text(value: unknown): string {
    return typeof value === "string" ? value.trim() : "";
  }

  private static nullableText(value: unknown): string | null {
    const text = KnowledgeCatalog.text(value);
    return text ? text : null;
  }

  private static count(value: unknown): number {
    return typeof value === "number" && Number.isFinite(value)
      ? Math.max(0, Math.trunc(value))
      : 0;
  }

  private static ocrState(value: unknown): OcrState {
    switch (value) {
      case "queued":
      case "running":
      case "failed":
      case "partial":
      case "excluded":
        return value;
      default:
        return "done";
    }
  }
}
