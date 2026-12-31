// MIT-licensed project file (not derived from DeepTutor sources).

import type {
  OcrQueueListResponse,
  OcrQueueRecord,
} from "@/features/knowledge/api/ocrQueue";

import {
  CatalogBookRow,
  type CatalogBook,
  type KnowledgeCatalog,
} from "./catalog-model";
import type { CatalogQueueStatus, OcrQueueState } from "./ocr-queue-types";

/**
 * One incremental queue row, normalised for the book list. The raw API record
 * is never stored: strings, numbers and page lists are checked here so a
 * redacted shared-library row and a full admin row render through one path.
 */
export class OcrQueueFile {
  readonly kbId: string;
  readonly fileId: string;
  readonly name: string;
  /** Lower-case digest from the server; "" when the row does not carry one. */
  readonly sha256: string;
  readonly state: OcrQueueState;
  readonly enqueuedAt: number;
  readonly updatedAt: number;
  readonly hasGaps: boolean;
  readonly gapPages: readonly number[];
  /** Set when the row records a duplicate; such a row is never a book row. */
  readonly duplicateOf: string | null;
  readonly replaces: string | null;
  /** Present only when the server included it: an admin reading its own KB. */
  readonly error: string | null;

  constructor(init: {
    kbId: string;
    fileId: string;
    name: string;
    sha256?: string;
    state: OcrQueueState;
    enqueuedAt?: number;
    updatedAt?: number;
    hasGaps?: boolean;
    gapPages?: readonly number[];
    duplicateOf?: string | null;
    replaces?: string | null;
    error?: string | null;
  }) {
    this.kbId = init.kbId;
    this.fileId = init.fileId;
    this.name = init.name;
    this.sha256 = init.sha256 ?? "";
    this.state = init.state;
    this.enqueuedAt = init.enqueuedAt ?? 0;
    this.updatedAt = init.updatedAt ?? 0;
    this.hasGaps = init.hasGaps === true;
    this.gapPages = init.gapPages ?? [];
    this.duplicateOf = init.duplicateOf ?? null;
    this.replaces = init.replaces ?? null;
    this.error = init.error ?? null;
  }

  static read(kbId: string, record: OcrQueueRecord): OcrQueueFile | null {
    const fileId = OcrQueueFile.text(record.file_id);
    if (!fileId) return null;
    return new OcrQueueFile({
      kbId,
      fileId,
      name: OcrQueueFile.text(record.name) || "upload.pdf",
      sha256: OcrQueueFile.normalize(OcrQueueFile.text(record.sha256)),
      state: OcrQueueFile.stateOf(record.state),
      enqueuedAt: OcrQueueFile.number(record.enqueued_at),
      updatedAt: OcrQueueFile.number(record.updated_at),
      hasGaps: record.has_gaps === true,
      gapPages: OcrQueueFile.gapList(record.gap_pages),
      duplicateOf: OcrQueueFile.optionalText(record.duplicate_of),
      replaces: OcrQueueFile.optionalText(record.replaces),
      error: OcrQueueFile.optionalText(record.error),
    });
  }

  static list(
    kbId: string,
    response: OcrQueueListResponse,
  ): OcrQueueFile[] {
    const records = Array.isArray(response.files) ? response.files : [];
    const files: OcrQueueFile[] = [];
    for (const record of records) {
      if (!record || typeof record !== "object") continue;
      const file = OcrQueueFile.read(kbId, record);
      if (file) files.push(file);
    }
    return files;
  }

  get basename(): string {
    const slash = this.name.lastIndexOf("/");
    return slash === -1 ? this.name : this.name.slice(slash + 1);
  }

  get displayName(): string {
    return this.basename || this.name || "upload.pdf";
  }

  get pending(): boolean {
    return this.state === "queued" || this.state === "ocr_running";
  }

  get failed(): boolean {
    return this.state === "failed_or_manual";
  }

  get hidden(): boolean {
    return this.state === "excluded";
  }

  /**
   * Whether recognition finished but left pages to review. The server may
   * report `has_gaps` without listing the pages, so the entry stays visible
   * (and only the count is unknown) in that case.
   */
  get needsReview(): boolean {
    return (
      this.state === "ingested" &&
      (this.hasGaps || this.gapPages.length > 0)
    );
  }

  /** Pending review pages of an ingested book, or 0 when it has no gaps. */
  get gapCount(): number {
    return this.needsReview ? this.gapPages.length : 0;
  }

  get labelKey(): string | null {
    switch (this.state) {
      case "queued":
        return "Queued for recognition";
      case "ocr_running":
        return "Recognising";
      case "failed_or_manual":
        return "Recognition failed";
      default:
        return null;
    }
  }

  get hintKey(): string | null {
    return this.state === "queued"
      ? "Recognition starts in about 1 minute."
      : null;
  }

  /**
   * One plain sentence for the detail. The detail's chip, hint and
   * explanation all read this row, so a running row never sits beside a
   * catalogue failure sentence.
   */
  get explanationKey(): string | null {
    switch (this.state) {
      case "queued":
      case "ocr_running":
        return "Recognition is still running. Text search may be incomplete until it finishes.";
      case "failed_or_manual":
        return "Text recognition failed, so this book can't be opened.";
      case "ingested":
        return this.needsReview
          ? "Some pages weren't recognised; their text may be missing."
          : null;
      default:
        return null;
    }
  }

  get tone(): CatalogQueueStatus["tone"] {
    if (this.failed) return "failed";
    if (this.needsReview) return "warning";
    return this.pending ? "active" : "muted";
  }

  get catalogStatus(): CatalogQueueStatus {
    return {
      state: this.state,
      fileId: this.fileId,
      updatedAt: this.updatedAt,
      gapPages: this.gapCount,
      gapReview: this.needsReview,
      error: this.error,
      labelKey: this.labelKey,
      hintKey: this.hintKey,
      explanationKey: this.explanationKey,
      tone: this.tone,
      pending: this.pending,
      hidden: this.hidden,
      failed: this.failed,
    };
  }

  get fingerprint(): string {
    return [
      this.fileId,
      this.state,
      this.hasGaps ? "1" : "0",
      this.gapPages.join(","),
      this.duplicateOf ?? "",
      this.replaces ?? "",
      this.error ?? "",
      this.updatedAt,
    ].join("|");
  }

  /**
   * Whether this row's file name is one of `keys`, which the caller has
   * normalised: case-insensitive after Unicode NFC.
   */
  matches(keys: ReadonlySet<string>): boolean {
    return (
      keys.has(OcrQueueFile.normalize(this.name)) ||
      keys.has(OcrQueueFile.normalize(this.basename))
    );
  }

  /** NFC-normalised, lower-case text for file-name comparisons. */
  static normalize(value: string): string {
    return value.normalize("NFC").toLowerCase();
  }

  private static text(value: unknown): string {
    return typeof value === "string" ? value.trim() : "";
  }

  private static optionalText(value: unknown): string | null {
    const text = OcrQueueFile.text(value);
    return text ? text : null;
  }

  private static number(value: unknown): number {
    return typeof value === "number" && Number.isFinite(value) ? value : 0;
  }

  private static gapList(value: unknown): number[] {
    if (!Array.isArray(value)) return [];
    const pages: number[] = [];
    for (const page of value) {
      if (typeof page === "number" && Number.isInteger(page) && page >= 0) {
        pages.push(page);
      }
    }
    return [...new Set(pages)].sort((left, right) => left - right);
  }

  private static stateOf(value: unknown): OcrQueueState {
    switch (value) {
      case "queued":
      case "ocr_running":
      case "ingested":
      case "failed_or_manual":
      case "excluded":
        return value;
      default:
        return "unknown";
    }
  }
}

/**
 * The queue snapshot grouped by library. One request per KB feeds this index;
 * the list asks it for the newest row that matches a catalogue book.
 */
export class OcrQueueIndex {
  private readonly pages: ReadonlyMap<string, readonly OcrQueueFile[]>;
  private readonly known: ReadonlySet<string>;

  constructor(pages: ReadonlyMap<string, readonly OcrQueueFile[]>) {
    const sorted = new Map<string, readonly OcrQueueFile[]>();
    for (const [kbId, rows] of pages) {
      const ordered = [...rows].sort(
        (left, right) =>
          right.updatedAt - left.updatedAt ||
          right.enqueuedAt - left.enqueuedAt,
      );
      sorted.set(kbId, ordered);
    }
    this.pages = sorted;
    this.known = new Set(sorted.keys());
  }

  static empty(): OcrQueueIndex {
    return new OcrQueueIndex(new Map());
  }

  static fromEntries(entries: Iterable<OcrQueueFile>): OcrQueueIndex {
    const grouped = new Map<string, OcrQueueFile[]>();
    for (const entry of entries) {
      const rows = grouped.get(entry.kbId);
      if (rows) rows.push(entry);
      else grouped.set(entry.kbId, [entry]);
    }
    return new OcrQueueIndex(grouped);
  }

  entries(kbId: string): readonly OcrQueueFile[] {
    return this.pages.get(kbId) ?? [];
  }

  /** Whether this KB has been read, even if its queue is empty. */
  hasLibrary(kbId: string): boolean {
    return this.known.has(kbId);
  }

  all(): OcrQueueFile[] {
    return [...this.pages.values()].flat();
  }

  pendingKbIds(): string[] {
    const ids: string[] = [];
    for (const [kbId, rows] of this.pages) {
      if (rows.some((row) => row.pending)) ids.push(kbId);
    }
    return ids;
  }

  get hasPending(): boolean {
    return this.pendingKbIds().length > 0;
  }

  merged(
    updates: ReadonlyArray<readonly [string, readonly OcrQueueFile[]]>,
  ): OcrQueueIndex {
    const next = new Map(this.pages);
    for (const [kbId, rows] of updates) {
      // Duplicate rows stay in the index but never become a row of their own.
      next.set(kbId, rows);
    }
    return new OcrQueueIndex(next);
  }

  /**
   * The same index without one row. A successful delete uses this before its
   * follow-up read, so the row leaves the screen even when that read fails.
   */
  without(kbId: string, fileId: string): OcrQueueIndex {
    const rows = this.entries(kbId);
    if (!rows.some((row) => row.fileId === fileId)) return this;
    const next = new Map(this.pages);
    next.set(
      kbId,
      rows.filter((row) => row.fileId !== fileId),
    );
    return new OcrQueueIndex(next);
  }

  /**
   * The same index with every library outside `kbIds` dropped. Rows read for
   * a library the page no longer asks about are stale, and an empty set
   * clears the index so "All libraries" cannot list a pending row nobody
   * re-read.
   */
  retained(kbIds: ReadonlySet<string>): OcrQueueIndex {
    const next = new Map<string, readonly OcrQueueFile[]>();
    for (const [kbId, rows] of this.pages) {
      if (kbIds.has(kbId)) next.set(kbId, rows);
    }
    return new OcrQueueIndex(next);
  }

  get fingerprint(): string {
    return JSON.stringify(
      [...this.pages.entries()]
        .sort(([left], [right]) => left.localeCompare(right))
        .map(([kbId, rows]) => [
          kbId,
          rows.map((row) => row.fingerprint),
        ]),
    );
  }

  /**
   * The newest row about a book: the row carrying the catalogue's sha256 when
   * the book has one, else the row whose file name matches (case-insensitive,
   * NFC). A book carrying a digest never takes a same-name row that carries a
   * different digest: that row describes an older file, and its state must not
   * attach to the new book. A row without a digest may still match by name.
   * The newest row decides even when it is `excluded`, so an old excluded row
   * can never hide a newer ingested one.
   */
  match(
    kbId: string,
    book: Pick<CatalogBook, "documentKey" | "fileName" | "sha256">,
  ): OcrQueueFile | null {
    const rows = this.entries(kbId);
    if (!rows.length) return null;
    const digest = OcrQueueFile.normalize(book.sha256 ?? "");
    if (digest) {
      const byDigest = rows.find(
        (row) => row.duplicateOf === null && row.sha256 === digest,
      );
      if (byDigest) return byDigest;
      const names = OcrQueueIndex.nameKeys(book);
      return (
        rows.find(
          (row) =>
            row.duplicateOf === null && !row.sha256 && row.matches(names),
        ) ?? null
      );
    }
    const names = OcrQueueIndex.nameKeys(book);
    return (
      rows.find((row) => row.duplicateOf === null && row.matches(names)) ??
      null
    );
  }

  /**
   * The status the list and the detail both render for a book: its newest
   * queue row. Reading it from one place keeps the two views in step. A row
   * the catalogue keeps out of the list adds no status at all, so neither
   * view renders an empty container.
   */
  statusFor(
    kbId: string,
    book: Pick<CatalogBook, "documentKey" | "fileName" | "sha256">,
  ): CatalogQueueStatus | null {
    const file = this.match(kbId, book);
    if (!file || file.hidden) return null;
    const status = file.catalogStatus;
    // An ingested row without gaps or an error has no chip,
    // hint or explanation to show. Returning it would make the detail render
    // an empty status container.
    if (
      !status.labelKey &&
      !status.hintKey &&
      !status.gapReview &&
      !status.error
    ) {
      return null;
    }
    return status;
  }

  /**
   * The newest matching queue row's state, including an ingested row that
   * carries no chip of its own. The row still settles a catalogue state the
   * server has not updated yet.
   */
  stateFor(
    kbId: string,
    book: Pick<CatalogBook, "documentKey" | "fileName" | "sha256">,
  ): OcrQueueState | null {
    const file = this.match(kbId, book);
    return file && !file.hidden ? file.state : null;
  }

  private static nameKeys(
    book: Pick<CatalogBook, "documentKey" | "fileName">,
  ): Set<string> {
    const keys = new Set<string>();
    for (const value of [book.documentKey, book.fileName]) {
      if (!value) continue;
      keys.add(OcrQueueFile.normalize(value));
      const slash = value.lastIndexOf("/");
      if (slash >= 0) keys.add(OcrQueueFile.normalize(value.slice(slash + 1)));
    }
    return keys;
  }
}

/**
 * Catalogue rows with their queue state joined, plus the just-uploaded rows
 * the catalogue does not list yet. Pending rows lead the list.
 */
export class KnowledgeBookRows {
  readonly rows: CatalogBookRow[];
  readonly pending: CatalogBookRow[];

  constructor(rows: CatalogBookRow[], pending: CatalogBookRow[]) {
    this.rows = rows;
    this.pending = pending;
  }

  static build(
    catalog: KnowledgeCatalog | null,
    queue: OcrQueueIndex,
    options: {
      allTab: boolean;
      /** The one library a tab scopes the list to; null on "All libraries". */
      kbId?: string | null;
      etAlLabel?: string;
    },
  ): KnowledgeBookRows {
    if (!catalog) return new KnowledgeBookRows([], []);
    const scope = options.allTab ? null : (options.kbId ?? null);
    // Whether the catalogue page in hand is the whole catalogue. A queue row
    // missing from a shorter page may simply belong to a page not loaded yet.
    const fullyListed = catalog.items.length >= catalog.total;
    const rows: CatalogBookRow[] = [];
    const matched = new Set<string>();
    for (const book of catalog.items) {
      const file = queue.match(book.kbId, book);
      if (file) matched.add(file.fileId);
      rows.push(
        new CatalogBookRow(book, {
          allTab: options.allTab,
          etAlLabel: options.etAlLabel,
          // An operator-excluded row adds no chip: the book stays visible
          // exactly as the catalogue lists it.
          queue: file?.hidden ? null : queue.statusFor(book.kbId, book),
          queueState: file?.hidden ? null : (file?.state ?? null),
        }),
      );
    }
    const pendingFiles = queue
      .all()
      .filter((file) => !matched.has(file.fileId))
      .filter((file) => !file.hidden)
      .filter((file) => file.duplicateOf === null)
      .filter((file) => scope === null || file.kbId === scope)
      .filter((file) => file.pending || file.failed)
      // A row the loaded page does not list is only a new upload when the
      // catalogue is complete or the row was created after this page was
      // read (`enqueued_at` is epoch seconds, the snapshot is milliseconds).
      // Otherwise the book is on a page not loaded yet, and pinning the row
      // here would list the same upload twice.
      .filter(
        (file) =>
          fullyListed || file.enqueuedAt * 1000 > catalog.snapshotAt,
      )
      .sort((left, right) => right.updatedAt - left.updatedAt);
    const pending = pendingFiles.map(
      (file) =>
        new CatalogBookRow(
          KnowledgeBookRows.pendingBook(
            file,
            catalog.library(file.kbId)?.name ?? "",
          ),
          {
            allTab: options.allTab,
            etAlLabel: options.etAlLabel,
            queue: file.catalogStatus,
            pendingUpload: true,
          },
        ),
    );
    return new KnowledgeBookRows(rows, pending);
  }

  private static pendingBook(
    file: OcrQueueFile,
    libraryName: string,
  ): CatalogBook {
    return {
      bookId: `queue:${file.kbId}:${file.fileId}`,
      kbId: file.kbId,
      kbName: libraryName,
      kbSource: file.kbId.startsWith("user:") ? "user" : "admin",
      documentId: null,
      documentKey: null,
      fileName: file.displayName,
      sha256: file.sha256 || null,
      title: file.displayName,
      displayLabel: null,
      subtitle: null,
      authors: [],
      authorsEtAl: false,
      translators: [],
      edition: null,
      year: null,
      publisher: null,
      isbn: null,
      kind: "unknown",
      discipline: "unknown",
      pageCount: null,
      ocr: { state: "done", gapPages: 0 },
      indexed: false,
    };
  }
}
