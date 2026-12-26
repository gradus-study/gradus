// MIT-licensed project file (not derived from DeepTutor sources).

import { ReflowQueue } from "./reflow-queue";
import type { ReaderDataSource, ReaderPage } from "./types";

const sharedCaches = new WeakMap<
  ReaderDataSource,
  Map<string, ReaderPageCache>
>();

/**
 * One page cache per (data source, book), shared across mounts.
 *
 * The full-screen route can remount its client tree when navigation changes
 * `?page=`. A mount-local cache would then forget every decoded page and fetch
 * it again; the source-page endpoint is `no-store`, so each fetch is a visible
 * blank/re-render. Sharing the cache keeps a loaded page loaded.
 */
export function readerPageCacheFor(
  dataSource: ReaderDataSource,
  bookId: string,
): ReaderPageCache {
  let byBook = sharedCaches.get(dataSource);
  if (!byBook) {
    byBook = new Map();
    sharedCaches.set(dataSource, byBook);
  }
  let cache = byBook.get(bookId);
  if (!cache) {
    cache = new ReaderPageCache(dataSource, bookId);
    byBook.set(bookId, cache);
  }
  return cache;
}

/**
 * Loads a book's pages once and shares in-flight requests.
 *
 * The reader asks for the same page from several places — the active-page
 * effect, the near-viewport observer, and a retry — so the cache is what keeps
 * a continuous-scroll book from submitting duplicate `getPage` calls.
 */
export class ReaderPageCache {
  private readonly pages = new Map<string, ReaderPage>();
  private readonly inflight = new Map<string, Promise<ReaderPage>>();
  private readonly reflows = new ReflowQueue({
    fetchPages: (pageIds, signal) =>
      this.source.getReflowPages!(this.bookId, pageIds, signal),
    isSettled: (pageId) => {
      const page = this.pages.get(pageId);
      return page !== undefined && !page.reflowPending;
    },
    store: (page) => this.pages.set(page.id, page),
  });

  constructor(
    private readonly source: ReaderDataSource,
    private readonly bookId: string,
  ) {}

  get(pageId: string): ReaderPage | undefined {
    return this.pages.get(pageId);
  }

  /** Ask for this page again the next time it is wanted. */
  forget(pageId: string): void {
    this.pages.delete(pageId);
  }

  /** The pages already loaded, for seeding a remounted reader synchronously. */
  snapshot(): ReadonlyMap<string, ReaderPage> {
    return new Map(this.pages);
  }

  load(pageId: string): Promise<ReaderPage> {
    const cached = this.pages.get(pageId);
    if (cached) return Promise.resolve(cached);

    const pending = this.inflight.get(pageId);
    if (pending) return pending;

    const request = this.source.getPage(this.bookId, pageId).then(
      (loaded) => {
        // A reflow can settle first; the page image must not displace it.
        const page = this.pages.get(pageId) ?? loaded;
        this.pages.set(pageId, page);
        this.inflight.delete(pageId);
        return page;
      },
      (error: unknown) => {
        this.inflight.delete(pageId);
        throw error;
      },
    );
    this.inflight.set(pageId, request);
    return request;
  }

  /**
   * Replace a page whose reflow is pending with its settled version.
   *
   * Only an answer is stored. A failed or cancelled request rejects and leaves
   * the page pending, so the next visit asks again. Neighbours that came with
   * the answer are stored too, and `load` then returns them settled.
   */
  async loadReflow(pageId: string, signal: AbortSignal): Promise<ReaderPage> {
    const cached = this.pages.get(pageId);
    if (cached && !cached.reflowPending) return cached;
    if (!this.source.getReflowPages) return this.load(pageId);
    return this.reflows.request(pageId, signal);
  }
}
