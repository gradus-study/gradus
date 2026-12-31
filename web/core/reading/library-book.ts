// MIT-licensed project file (not derived from DeepTutor sources).

import type { components } from "@/contracts/generated/api";

import { fetchList } from "../http/try-again";
import { apiFetch, apiUrl } from "../http/client";
import { isNativeSourcePageUrl } from "../turn/source-pages";

import { decodeReaderBookId, readerLibraryName, type ReaderBookRef } from "./book-id";
import { ReaderBookCatalog } from "./catalog";
import { libraryFileMissing, originalState, rawFileUrl } from "./original-status";
import { AttachmentReaderDataSource } from "./attachment-file";
import type {
  ReaderBook,
  ReaderCatalogToc,
  ReaderDataSource,
  ReaderOpenLifecycleToken,
  ReaderPage,
  ReaderPageRef,
  ReaderToc,
} from "./types";

/** The catalogue fields the reader consumes, normalised once. */
export interface CatalogBookRecord {
  /** The library as reader ids name it. */
  kbName: string;
  documentKey: string;
  /** Persistent document id from the catalogue. */
  documentId: string;
  title: string;
  authors: string[];
  language: string | null;
  pageCount: number | null;
  isRecognizing?: boolean;
}

export interface ReaderCatalogLoader {
  (ref: ReaderBookRef, signal?: AbortSignal): Promise<CatalogBookRecord | null>;
}

/** The chapter catalog endpoint's raw payload for one book. */
export interface ReaderBookCatalogLoader {
  (ref: ReaderBookRef, signal?: AbortSignal): Promise<unknown>;
}

/** The reflow endpoint's raw payload, kept behind the reader adapter. */
export interface ReaderReflowPagesLoader {
  (
    ref: ReaderBookRef,
    first: number,
    count: number,
    signal: AbortSignal | undefined,
    documentId: string,
  ): Promise<unknown>;
}

/** A book opens without the answer when the server takes longer than this. */
const AVAILABILITY_TIMEOUT_MS = 5_000;

/** What is known of the file behind a book. */
export interface ReaderAvailability {
  /** Why it has nothing to read; undefined while it is there. */
  unavailable?: ReaderBook["unavailable"];
  /** Names the opening index of a PDF that has one. */
  openingIndex?: string;
  /** True when the original file response reports a PDF Content-Type. */
  isPdf?: boolean;
}

export interface ReaderAvailabilityLoader {
  (
    ref: ReaderBookRef,
    documentId: string,
    documentKey?: string,
  ): Promise<ReaderAvailability>;
}

const CATALOG_PAGE_LIMIT = 200;
const CATALOG_SCAN_LIMIT = 10_000;

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function positiveInteger(value: unknown): number | null {
  const number = typeof value === "number" ? value : Number(value);
  return Number.isSafeInteger(number) && number > 0 ? number : null;
}

function authorsOf(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const names: string[] = [];
  for (const author of value) {
    if (typeof author === "string") {
      if (author.trim()) names.push(author.trim());
    } else if (author && typeof author === "object") {
      const name = text((author as Record<string, unknown>).name);
      if (name) names.push(name);
    }
  }
  return names;
}

/** What a row of the catalogue says about its book; null when nothing can name it. */
export function catalogRecord(row: unknown): CatalogBookRecord | null {
  if (!row || typeof row !== "object") return null;
  const item = row as Record<string, unknown>;
  const kbName = readerLibraryName({
    kbId: text(item.kb_id),
    kbName: text(item.kb_name),
    kbSource: text(item.kb_source),
  });
  const documentKey = text(item.path) || text(item.file_name);
  const documentId = text(item.document_id);
  if (!kbName || !documentId) return null;
  const title = text(item.title);
  const subtitle = text(item.subtitle);
  const { state } = (item.ocr ?? {}) as Record<string, unknown>;
  return {
    kbName,
    documentKey,
    documentId,
    // The header shows the book's display label, not the bare main title.
    // A book like "4G: LTE-Advanced Pro and the Road to 5G" carries "4G" in
    // `title` and the complete label in `display_label`; prefer the label and
    // rebuild it from title + subtitle only when the catalog omitted it.
    title:
      text(item.display_label) ||
      (title && subtitle ? `${title}: ${subtitle}` : title || subtitle) ||
      documentKey || documentId,
    authors: authorsOf(item.authors),
    language: text(item.language) || null,
    pageCount: positiveInteger(item.page_count),
    isRecognizing: state === "queued" || state === "running",
  };
}

/**
 * Find one catalogue row by the library and document a reader id names.
 *
 * A citation may carry the library's full id where the catalogue page uses the
 * bare name, so either one matches. A bare name means the caller's own library
 * if there is one, as on the server, even when a public one is listed before it.
 *
 * `GET /api/kb-catalog/books` is a paginated list, not a single-book route.
 * The page size stays at the endpoint's maximum so a normal library is one
 * request; larger libraries are walked until the row or the end is reached.
 */
async function defaultCatalogLoader(
  ref: ReaderBookRef,
  signal?: AbortSignal,
): Promise<CatalogBookRecord | null> {
  let offset = 0;
  while (offset < CATALOG_SCAN_LIMIT) {
    const params = new URLSearchParams({
      limit: String(CATALOG_PAGE_LIMIT),
      offset: String(offset),
    });
    const response = await fetchList(
      apiUrl(`/api/kb-catalog/books?${params.toString()}`),
      { cache: "no-store", signal },
    );
    if (!response.ok) {
      throw new Error(`Knowledge catalogue request failed (${response.status})`);
    }
    const payload = (await response.json()) as Record<string, unknown>;
    const items = Array.isArray(payload.items) ? payload.items : [];
    let shared: CatalogBookRecord | null = null;
    for (const item of items) {
      const record = catalogRecord(item);
      if (!record || record.documentId !== ref.documentId) {
        continue;
      }
      const row = item as Record<string, unknown>;
      if (text(row.kb_id) === ref.kbName) return record;
      if (record.kbName !== ref.kbName) continue;
      if (text(row.kb_source) === "user") return record;
      shared ??= record;
    }
    if (shared) return shared;
    offset += items.length;
    const total = Number(payload.total);
    if (!items.length || (Number.isFinite(total) && offset >= total)) break;
  }
  return null;
}

/** The book-catalog route's non-2xx answer, with the status that caused it. */
export class ReaderBookCatalogHttpError extends Error {
  constructor(
    readonly status: number,
    /** The route's Retry-After delay, when it asked the reader to come back. */
    readonly retryAfterMs: number | null = null,
  ) {
    super(`Book catalog request failed (${status})`);
    this.name = "ReaderBookCatalogHttpError";
  }

  /**
   * Whether asking again could produce a different answer.
   *
   * A 5xx is a transient server failure, and 429 means the server asked us to
   * back off rather than that the book is unreadable. Any other 4xx is the
   * endpoint saying this request will never succeed (not indexed, connected
   * elsewhere, unreadable), so the drawer must not offer a retry that cannot
   * help.
   */
  get retryable(): boolean {
    return this.status >= 500 || this.status === 429;
  }
}

/**
 * `GET /api/knowledge-bases/{kb}/book-catalog?document_id=…`
 *
 * The payload is normalised by `ReaderBookCatalog`; this class only owns the
 * request. A non-2xx answer is thrown so the caller can distinguish a retry
 * from the book's own "no catalog" answer.
 */
export class ReaderBookCatalogApi {
  /**
   * The backend builds the catalog inside this request and bounds that build
   * at `TreeCatalogBuilder.BUILD_TIMEOUT_SECONDS` (60 s) in
   * deeptutor/services/rag/pipelines/library_search/book_catalog.py. The client
   * deadline leaves room for that build plus the response, and is the only
   * deadline: a second automatic request would start a second concurrent
   * build.
   */
  static readonly REQUEST_TIMEOUT_MS = 75_000;

  static async load(
    ref: ReaderBookRef,
    signal?: AbortSignal,
  ): Promise<unknown> {
    if (!ref.documentId) throw new Error("A reader book needs a document id");
    const query = new URLSearchParams({ document_id: ref.documentId });
    const response = await apiFetch(
      apiUrl(
        `/api/knowledge-bases/${encodeURIComponent(ref.kbName)}/book-catalog?${query.toString()}`,
      ),
      { cache: "no-store", signal },
    );
    if (!response.ok) {
      throw new ReaderBookCatalogHttpError(
        response.status,
        ReaderBookCatalogApi.retryAfterMs(response.headers.get("retry-after")),
      );
    }
    return response.json();
  }

  /** Retry-After is seconds on this route; anything else is no instruction. */
  private static retryAfterMs(value: string | null): number | null {
    const seconds = Number(value?.trim());
    return Number.isFinite(seconds) && seconds > 0
      ? Math.round(seconds * 1000)
      : null;
  }
}

function pageNumberFromId(pageId: string): number | null {
  const number = Number(String(pageId || "").trim());
  return Number.isSafeInteger(number) && number > 0 ? number : null;
}

function pageRef(pageNumber: number): ReaderPageRef {
  return {
    id: String(pageNumber),
    title: "",
    chapterId: "",
    chapterTitle: "",
    index: pageNumber - 1,
  };
}

/**
 * The exact native source-page URL for one PDF page.
 *
 * `GET /api/knowledge-bases/{kb}/source-page` returns the rendered page image
 * only: it has no text-block or quality fields over the wire. The reader's
 * contract still needs a URL, so this is the one place that builds it, using
 * the same allow-list as the Mastery source presentation.
 */
export function sourcePageUrl(
  kbName: string,
  documentId: string,
  page: number,
): string | null {
  const query = new URLSearchParams({
    document_id: documentId,
    page: String(page),
  });
  const url = apiUrl(
    `/api/knowledge-bases/${encodeURIComponent(kbName)}/source-page?${query.toString()}`,
  );
  return isNativeSourcePageUrl(url) ? url : null;
}

/** The trusted server-rendered blocks of consecutive physical pages. */
export function reflowPagesUrl(
  kbName: string,
  documentId: string,
  first: number,
  count: number,
): string {
  const query = new URLSearchParams({
    document_id: documentId,
    first: String(first),
    count: String(count),
  });
  return apiUrl(
    `/api/knowledge-bases/${encodeURIComponent(kbName)}/reflow-pages?${query.toString()}`,
  );
}

/** The access check had no capacity to decide; the same request may succeed. */
export class ReaderReflowBusyError extends Error {}

async function defaultReflowPagesLoader(
  ref: ReaderBookRef,
  first: number,
  count: number,
  signal: AbortSignal | undefined,
  documentId: string,
): Promise<unknown> {
  const response = await apiFetch(
    reflowPagesUrl(ref.kbName, documentId, first, count),
    { cache: "no-store", signal },
  );
  if (response.status === 503) throw new ReaderReflowBusyError();
  if (!response.ok) {
    throw new Error(`Reflow pages request failed (${response.status})`);
  }
  return response.json();
}

type ReflowPagePayload = Required<components["schemas"]["ReflowPageResponse"]>;

function reflowPagePayload(value: unknown): ReflowPagePayload | null {
  if (!value || typeof value !== "object") return null;
  const payload = value as Record<string, unknown>;
  const page = positiveInteger(payload.page);
  if (page === null) return null;
  const quality = payload.quality;
  if (quality !== "ok" && quality !== "low" && quality !== "missing") return null;
  if (!Array.isArray(payload.blocks)) return null;
  const blocks = payload.blocks.flatMap((item) => {
    if (!item || typeof item !== "object") return [];
    const block = item as Record<string, unknown>;
    return typeof block.id === "string" && block.id.trim() && typeof block.html === "string"
      ? [{ id: block.id, html: block.html }]
      : [];
  });
  if (quality === "ok" && blocks.length === 0) return null;
  return { page, quality, blocks };
}

/**
 * Whether a book is gone. Only the server's own 404 counts; any other trouble
 * leaves the book to its pages, which report their failures and can be retried.
 *
 * A hidden library answers 404 like a missing one, on every route. An open
 * library names the pages of a file it does not have unreadable (422), so
 * there the file itself is what is missing.
 */
async function defaultAvailabilityLoader(
  ref: ReaderBookRef,
  documentId: string,
  documentKey?: string,
): Promise<ReaderAvailability> {
  try {
    // Inside the try: Safari before 16 does not have `AbortSignal.timeout`.
    const limit = AbortSignal.timeout(AVAILABILITY_TIMEOUT_MS);
    const index = documentKey && isPdfDocumentKey(documentKey) ? "latest" : undefined;
    const original = rawFileUrl(ref.kbName, documentId, index);
    const { status, openingIndex, isPdf } = await originalState(original, limit);
    if (status !== 404) {
      return {
        openingIndex,
        ...(isPdf || (documentKey && isPdfDocumentKey(documentKey))
          ? { isPdf: true }
          : {}),
      };
    }
    return { unavailable: await libraryFileMissing(ref, limit) };
  } catch {
    return {};
  }
}

/** Whether a raw document is a PDF the browser-side viewer can open. */
export function isPdfDocumentKey(documentKey: string): boolean {
  return documentKey.trim().toLowerCase().endsWith(".pdf");
}

/**
 * The reader's real data source.
 *
 * Books come from the metadata catalogue. A page always knows its native
 * source-page image; its reflowed text is a separate request that brings
 * several pages. The synthetic source remains available for tests/demo.
 *
 * The reading pages are the first paint: `getToc` never waits for the
 * book-catalog route. `getTocCatalog` fetches the chapter tree when the
 * drawer can show it. A book without a catalog (`source: "none"` or an empty
 * tree) is not an error; a failure is reported through `tocCatalogFailed` so
 * the drawer can offer its retry.
 */
export class ExistingApiReaderDataSource implements ReaderDataSource {
  /**
   * How many Retry-After answers one catalog request may wait through.
   *
   * A 503 with Retry-After means the shared backend build is still running
   * and the route will join it; the reader honours that instruction
   * sequentially rather than surfacing a false "no catalog". The bound keeps
   * a build that never finishes from pinning the drawer to its spinner.
   */
  private static readonly RETRY_AFTER_ATTEMPTS = 3;
  /** The route's own Retry-After for an access check without capacity. */
  private static readonly REFLOW_BUSY_WAIT_MS = 1_000;

  private readonly catalog = new Map<string, Promise<CatalogBookRecord | null>>();
  /** StrictMode effect replay carries the same token and is still one open. */
  private readonly openLifecycles = new Map<string, ReaderOpenLifecycleToken>();
  private readonly slides = new Map<
    string,
    {
      identity: readonly [kbName: string, documentId: string, documentKey: string];
      source: AttachmentReaderDataSource;
    }
  >();
  private readonly bookCatalogs = new Map<string, Promise<ReaderCatalogToc | null>>();
  /** Books whose last catalog attempt failed in a way a retry can fix. */
  private readonly retryableBookCatalogFailures = new Set<string>();
  /** Books the endpoint refused; asking again cannot produce a tree. */
  private readonly permanentBookCatalogFailures = new Set<string>();

  constructor(
    private readonly loadCatalog: ReaderCatalogLoader = defaultCatalogLoader,
    private readonly loadBookCatalog: ReaderBookCatalogLoader =
      ReaderBookCatalogApi.load,
    private readonly loadReflowPages: ReaderReflowPagesLoader = defaultReflowPagesLoader,
    private readonly loadAvailability: ReaderAvailabilityLoader = defaultAvailabilityLoader,
  ) {}

  private bookRef(bookId: string): ReaderBookRef {
    const ref = decodeReaderBookId(bookId);
    if (!ref) throw new Error(`Unknown reader book: ${bookId}`);
    return ref;
  }

  private record(
    bookId: string,
    ref: ReaderBookRef,
    signal?: AbortSignal,
  ): Promise<CatalogBookRecord | null> {
    let pending = this.catalog.get(bookId);
    if (!pending) {
      pending = this.loadCatalog(ref, signal)
        .catch((error: unknown) => {
          if (this.catalog.get(bookId) === pending) {
            this.catalog.delete(bookId);
          }
          throw error;
        });
      this.catalog.set(bookId, pending);
    }
    return pending;
  }

  /** The parsed chapter tree, or null when this book has no usable catalog. */
  private tree(
    bookId: string,
    ref: ReaderBookRef,
    signal?: AbortSignal,
  ): Promise<ReaderCatalogToc | null> {
    let pending = this.bookCatalogs.get(bookId);
    if (!pending) {
      pending = this.requestTree(bookId, ref, signal);
      this.bookCatalogs.set(bookId, pending);
    }
    return pending;
  }

  /**
   * Load the tree with one request per attempt whose deadline covers the
   * backend build.
   *
   * The route builds the catalog in the request path and bounds that build
   * at `TreeCatalogBuilder.BUILD_TIMEOUT_SECONDS`, so the client waits
   * `ReaderBookCatalogApi.REQUEST_TIMEOUT_MS` per attempt. A 503 carrying
   * Retry-After is the route's "the shared build is still running"; the next
   * request joins that build after the stated delay, sequentially. A timeout,
   * a network error, a 429 and a 5xx without Retry-After are retryable
   * misses; any other 4xx is permanent and is not offered as a retry. A
   * caller signal aborts the wait and the request when the reader leaves this
   * book; the backend's shared build keeps running either way.
   */
  private async requestTree(
    bookId: string,
    ref: ReaderBookRef,
    signal?: AbortSignal,
  ): Promise<ReaderCatalogToc | null> {
    this.retryableBookCatalogFailures.delete(bookId);
    this.permanentBookCatalogFailures.delete(bookId);
    for (let attempt = 0; ; attempt += 1) {
      try {
        return await this.loadTreeOnce(bookId, ref, signal);
      } catch (error) {
        if (
          error instanceof ReaderBookCatalogHttpError &&
          error.retryAfterMs !== null &&
          attempt + 1 < ExistingApiReaderDataSource.RETRY_AFTER_ATTEMPTS
        ) {
          try {
            await ExistingApiReaderDataSource.wait(error.retryAfterMs, signal);
          } catch {
            // The reader moved to another book while waiting; this answer no
            // longer belongs to anything on screen.
            this.bookCatalogs.delete(bookId);
            return null;
          }
          continue;
        }
        // A failed entry is not cached: the drawer's retry asks the endpoint
        // again instead of serving the miss for the rest of the session.
        this.bookCatalogs.delete(bookId);
        if (error instanceof ReaderBookCatalogHttpError && !error.retryable) {
          this.permanentBookCatalogFailures.add(bookId);
        } else {
          this.retryableBookCatalogFailures.add(bookId);
        }
        return null;
      }
    }
  }

  /** One request; a timeout is a retryable miss, not an exception. */
  private async loadTreeOnce(
    bookId: string,
    ref: ReaderBookRef,
    signal?: AbortSignal,
  ): Promise<ReaderCatalogToc | null> {
    const abort =
      typeof AbortController === "undefined" ? null : new AbortController();
    // The deadline owns its own controller, so a caller's book switch has to
    // be forwarded to it rather than replacing it.
    const forwardAbort = () => abort?.abort();
    if (signal?.aborted) forwardAbort();
    else signal?.addEventListener("abort", forwardAbort, { once: true });
    let timedOut = false;
    try {
      const payload = await ExistingApiReaderDataSource.withTimeout(
        this.loadBookCatalog(ref, abort?.signal),
        ReaderBookCatalogApi.REQUEST_TIMEOUT_MS,
        () => {
          timedOut = true;
          abort?.abort();
        },
      );
      if (timedOut) throw new TypeError("Book catalog request timed out");
      // A payload that names no tree is an answer, not a failure, and is
      // cached like a tree so the drawer never retries such a book.
      return ReaderBookCatalog.fromPayload(payload);
    } finally {
      signal?.removeEventListener("abort", forwardAbort);
    }
  }

  /** Wait out a Retry-After delay, rejecting early when the caller leaves. */
  private static wait(ms: number, signal?: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
      if (signal?.aborted) {
        reject(new DOMException("Aborted", "AbortError"));
        return;
      }
      const timer = setTimeout(() => {
        signal?.removeEventListener("abort", onAbort);
        resolve();
      }, ms);
      const onAbort = () => {
        clearTimeout(timer);
        reject(new DOMException("Aborted", "AbortError"));
      };
      signal?.addEventListener("abort", onAbort, { once: true });
    });
  }

  async getBook(bookId: string, signal?: AbortSignal): Promise<ReaderBook> {
    const ref = this.bookRef(bookId);
    const lifecycle = this.openLifecycles.get(bookId);
    const book = await this.record(bookId, ref, signal);
    // A catalogue request can outlive its open. Its result may still satisfy
    // that caller, but must not select or replace the shared slides source.
    if (lifecycle && this.openLifecycles.get(bookId) !== lifecycle) {
      return { id: bookId, title: book?.title ?? ref.documentId };
    }
    if (!book) {
        const probe = await this.loadAvailability(ref, ref.documentId);
        if (!probe.unavailable) {
          return {
            id: bookId,
            title: ref.documentId,
            originalPdfUrl: probe.isPdf
              ? rawFileUrl(ref.kbName, ref.documentId, probe.openingIndex)
              : undefined,
            hasOpeningIndex: Boolean(probe.openingIndex),
          };
        }
        return { id: bookId, title: ref.documentId, unavailable: probe.unavailable };
    }
    const slides = this.slidesFor(bookId, book);
    if (slides) return slides.getBook(bookId, signal);
    const documentId = ref.documentId;
    const documentKey = book.documentKey;
    const { unavailable, openingIndex, isPdf } = await this.loadAvailability(
      ref,
      documentId,
      documentKey,
    );
    // The catalogue is read page by page, and has nothing to add here.
    if (unavailable) return { id: bookId, title: book.title, unavailable };
    return {
      id: bookId,
      title: book.title === documentKey ? documentKey.split("/").pop()! : book.title,
      authors: book?.authors.length ? book.authors : undefined,
      language: book?.language ?? undefined,
      pageCount: book?.pageCount,
      isRecognizing: book?.isRecognizing,
      // Only a PDF has an original the PDF.js view can present; every other
      // raw type keeps the page-image view (and its fallbacks).
      originalPdfUrl: isPdf
        ? rawFileUrl(ref.kbName, documentId, openingIndex)
        : null,
      hasOpeningIndex: Boolean(openingIndex),
    };
  }

  beginOpen(bookId: string, lifecycle: ReaderOpenLifecycleToken): void {
    // A genuinely new open must not reuse a request from the prior open,
    // even while it is pending. StrictMode effect replay supplies the same
    // token, so it leaves that request available to the replayed setup.
    if (this.openLifecycles.get(bookId) === lifecycle) return;
    this.openLifecycles.set(bookId, lifecycle);
    this.catalog.delete(bookId);
  }

  async isStillRecognizing(bookId: string, signal?: AbortSignal): Promise<boolean> {
    this.catalog.delete(bookId);
    return (await this.record(bookId, this.bookRef(bookId), signal))?.isRecognizing === true;
  }

  async getToc(bookId: string): Promise<ReaderToc> {
    const ref = this.bookRef(bookId);
    const lifecycle = this.openLifecycles.get(bookId);
    const book = await this.record(bookId, ref);
    if (lifecycle && this.openLifecycles.get(bookId) !== lifecycle) {
      return this.pageToc(bookId, book?.pageCount);
    }
    const slides = this.slidesFor(bookId, book);
    if (slides) return slides.getToc(bookId);
    return this.pageToc(bookId, book?.pageCount);
  }

  /**
   * The chapter tree fetched beside the reading pages.
   *
   * Callers show `getToc` first and merge this when it resolves, so a slow or
   * missing catalog costs the drawer an upgrade, never the first page.
   */
  async getTocCatalog(
    bookId: string,
    signal?: AbortSignal,
  ): Promise<ReaderCatalogToc | null> {
    const ref = this.bookRef(bookId);
    return this.tree(bookId, ref, signal);
  }

  /** Slides are selected by current display metadata, never by the route identity. */
  private slidesFor(bookId: string, book: CatalogBookRecord | null): AttachmentReaderDataSource | null {
    if (!book || !/\.pptx?$/i.test(book.documentKey)) return null;
    const identity = [book.kbName, book.documentId, book.documentKey] as const;
    let slides = this.slides.get(bookId);
    if (!slides || slides.identity.some((part, index) => part !== identity[index])) {
      slides?.source.dispose();
      const source = new AttachmentReaderDataSource({
        kind: "library",
        kbName: book.kbName,
        documentId: book.documentId,
        filename: book.documentKey.split("/").pop()!,
      });
      slides = { identity, source };
      this.slides.set(bookId, slides);
    }
    return slides.source;
  }

  dispose(): void {
    for (const slides of this.slides.values()) slides.source.dispose();
    this.slides.clear();
  }

  /** The current catalogue filename can label slides while conversion is pending. */
  fileName(bookId: string): string {
    return this.slides.get(bookId)?.source.fileName(bookId) ?? "";
  }

  /**
   * Whether the last catalog attempt failed in a way a retry can fix.
   *
   * Only a timeout, a network error, a 429 and a 5xx count. A book that has
   * no catalog (`source: "none"`, an empty tree, an unusable payload) answers
   * with null without failing, and any other 4xx is permanent, so neither
   * offers a retry that could not produce a tree.
   */
  tocCatalogFailed(bookId: string): boolean {
    return this.retryableBookCatalogFailures.has(bookId);
  }

  /**
   * Whether the endpoint refused the catalog outright (404, 409, 422, …).
   *
   * A permanent miss is not an error to report: the drawer keeps the page
   * list, shows no "couldn't load" retry, and does not ask again on reopen.
   */
  tocCatalogPermanent(bookId: string): boolean {
    return this.permanentBookCatalogFailures.has(bookId);
  }

  /**
   * Resolve with the promise's value, or with null when `ms` elapses first.
   *
   * The book catalog is an upgrade to the drawer, so a stuck request must not
   * keep anything waiting: the reading pages are already on screen, and null
   * leaves it there.
   */
  private static async withTimeout<T>(
    promise: Promise<T>,
    ms: number,
    onTimeout?: () => void,
  ): Promise<T | null> {
    // A timeout aborts the request, so its rejection lands after the race has
    // already settled; keep that late rejection from going unhandled.
    void promise.catch(() => {});
    let timer: ReturnType<typeof setTimeout> | undefined;
    const deadline = new Promise<null>((resolve) => {
      timer = setTimeout(() => {
        onTimeout?.();
        resolve(null);
      }, ms);
    });
    try {
      return await Promise.race([promise, deadline]);
    } finally {
      if (timer !== undefined) clearTimeout(timer);
    }
  }

  private pageToc(bookId: string, pageCount: number | null | undefined): ReaderToc {
    const count = Math.max(1, pageCount ?? 1);
    const pages = Array.from({ length: count }, (_, index) => pageRef(index + 1));
    return { bookId, pages };
  }

  async getPage(bookId: string, pageId: string): Promise<ReaderPage> {
    const ref = this.bookRef(bookId);
    const lifecycle = this.openLifecycles.get(bookId);
    const book = await this.record(bookId, ref).catch(() => null);
    const isStale = lifecycle && this.openLifecycles.get(bookId) !== lifecycle;
    const slides = isStale ? null : this.slidesFor(bookId, book);
    if (slides) return slides.getPage(bookId, pageId);
    const pageNumber = pageNumberFromId(pageId);
    if (!pageNumber) throw new Error(`Page ${pageId} not found`);
    const { documentId } = ref;
    return {
      ...pageRef(pageNumber),
      bookId,
      quality: "missing",
      blocks: [],
      imageUrl: documentId ? sourcePageUrl(ref.kbName, documentId, pageNumber) : null,
      reflowPending: Boolean(documentId),
    };
  }

  async getReflowPages(
    bookId: string,
    pageIds: readonly string[],
    signal?: AbortSignal,
  ): Promise<ReadonlyMap<string, ReaderPage>> {
    const numbers = pageIds.map(pageNumberFromId);
    const first = numbers[0];
    if (!first || numbers.some((number, offset) => number !== first + offset)) {
      throw new Error("Reflowed pages are requested as one consecutive run");
    }
    const ref = this.bookRef(bookId);
    const { documentId } = ref;
    const answer = await this.reflowAnswer(ref, first, pageIds.length, signal, documentId);
    const items = (answer as { pages?: unknown } | null)?.pages;
    if (!Array.isArray(items)) throw new Error("Reflow pages have an unusable payload");
    const pages = new Map<string, ReaderPage>();
    for (const item of items) {
      const payload = reflowPagePayload(item);
      const pageId = String(payload?.page);
      if (!payload || !pageIds.includes(pageId)) continue;
      const { reflowPending: _pending, ...page } = await this.getPage(bookId, pageId);
      pages.set(pageId, {
        ...page,
        quality: payload.quality,
        blocks: payload.quality === "missing" ? [] : [...payload.blocks],
      });
    }
    return pages;
  }

  private async reflowAnswer(
    ref: ReaderBookRef,
    first: number,
    count: number,
    signal: AbortSignal | undefined,
    documentId: string,
  ): Promise<unknown> {
    for (let attempt = 1; ; attempt += 1) {
      try {
        return await this.loadReflowPages(ref, first, count, signal, documentId);
      } catch (error) {
        if (
          !(error instanceof ReaderReflowBusyError) ||
          attempt >= ExistingApiReaderDataSource.RETRY_AFTER_ATTEMPTS
        ) {
          throw error;
        }
        await ExistingApiReaderDataSource.wait(
          ExistingApiReaderDataSource.REFLOW_BUSY_WAIT_MS,
          signal,
        );
      }
    }
  }
}
