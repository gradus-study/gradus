// MIT-licensed project file (not derived from DeepTutor sources).

import type { ReaderPage } from "./types";

/** Pages one request may name; the route refuses more. */
export const REFLOW_BATCH_PAGES = 8;

/**
 * Pages come into reach one observer callback at a time. Waiting this long
 * turns the pages of one screen into one request, and lets a page that left
 * and came back keep the request it already has.
 */
const GATHER_MS = 40;

/**
 * Requests on the wire at once. While both are busy the learner may scroll on;
 * pages that left in the meantime are then never asked for.
 */
const MAX_ACTIVE = 2;

interface Waiter {
  pageId: string;
  resolve: (page: ReaderPage) => void;
  reject: (error: unknown) => void;
}

interface Batch {
  pageIds: readonly string[];
  abort: AbortController;
  waiters: Set<Waiter>;
}

export interface ReflowQueueOptions {
  fetchPages: (
    pageIds: readonly string[],
    signal: AbortSignal,
  ) => Promise<ReadonlyMap<string, ReaderPage>>;
  /** Whether a page needs no request, so reading ahead does not repeat it. */
  isSettled: (pageId: string) => boolean;
  /** Keeps every answered page, including those read ahead of a request. */
  store: (page: ReaderPage) => void;
}

function pageNumber(pageId: string): number | null {
  const number = Number(pageId);
  return Number.isSafeInteger(number) && number > 0 ? number : null;
}

function aborted(): DOMException {
  return new DOMException("Aborted", "AbortError");
}

/**
 * Turns single-page wishes into requests for runs of consecutive pages.
 *
 * The server checks access once per request, and that check takes longer than
 * reading the pages. A run also continues past the wanted pages in the
 * direction of travel, so steady reading finds the next pages already here.
 */
export class ReflowQueue {
  private readonly waiting = new Set<Waiter>();
  private readonly active = new Set<Batch>();
  private timer: ReturnType<typeof setTimeout> | null = null;
  private lastWanted: number | null = null;
  private direction: 1 | -1 = 1;

  constructor(private readonly options: ReflowQueueOptions) {}

  request(pageId: string, signal: AbortSignal): Promise<ReaderPage> {
    if (signal.aborted) return Promise.reject(aborted());
    return new Promise((resolve, reject) => {
      const forget = () => signal.removeEventListener("abort", leave);
      const waiter: Waiter = {
        pageId,
        resolve: (page) => {
          forget();
          resolve(page);
        },
        reject: (error) => {
          forget();
          reject(error);
        },
      };
      const leave = () => {
        this.waiting.delete(waiter);
        for (const batch of this.active) batch.waiters.delete(waiter);
        waiter.reject(aborted());
        // An abandoned batch is cancelled at the next tick, not here: a page
        // turn drops one page and wants its neighbour in the same commit.
        this.schedule();
      };
      signal.addEventListener("abort", leave, { once: true });
      const batch = [...this.active].find((item) => item.pageIds.includes(pageId));
      (batch?.waiters ?? this.waiting).add(waiter);
      this.schedule();
    });
  }

  private schedule(): void {
    this.timer ??= setTimeout(() => {
      this.timer = null;
      this.pump();
    }, GATHER_MS);
  }

  private pump(): void {
    for (const batch of [...this.active]) {
      if (batch.waiters.size > 0) continue;
      this.active.delete(batch);
      batch.abort.abort();
    }
    while (this.active.size < MAX_ACTIVE && this.waiting.size > 0) {
      this.start(this.nextRun());
    }
  }

  /** The run around the page wanted last: that is where the learner is now. */
  private nextRun(): string[] {
    const wanted = new Set([...this.waiting].map((waiter) => waiter.pageId));
    const newest = [...wanted].at(-1)!;
    const start = pageNumber(newest);
    if (start === null) return [newest];
    if (this.lastWanted !== null && start !== this.lastWanted) {
      this.direction = start > this.lastWanted ? 1 : -1;
    }
    this.lastWanted = start;

    let first = start;
    let last = start;
    const size = () => last - first + 1;
    while (size() < REFLOW_BATCH_PAGES && wanted.has(String(first - 1))) first -= 1;
    while (size() < REFLOW_BATCH_PAGES && wanted.has(String(last + 1))) last += 1;
    const idle = (number: number) =>
      number > 0 &&
      !this.options.isSettled(String(number)) &&
      ![...this.active].some((batch) => batch.pageIds.includes(String(number)));
    if (this.direction > 0) {
      while (size() < REFLOW_BATCH_PAGES && idle(last + 1)) last += 1;
    } else {
      while (size() < REFLOW_BATCH_PAGES && idle(first - 1)) first -= 1;
    }
    return Array.from({ length: size() }, (_, offset) => String(first + offset));
  }

  private start(pageIds: string[]): void {
    const waiters = new Set(
      [...this.waiting].filter((waiter) => pageIds.includes(waiter.pageId)),
    );
    for (const waiter of waiters) this.waiting.delete(waiter);
    const batch: Batch = { pageIds, abort: new AbortController(), waiters };
    this.active.add(batch);
    void this.options.fetchPages(pageIds, batch.abort.signal).then(
      (pages) => this.finish(batch, pages, null),
      (error: unknown) => this.finish(batch, new Map(), error),
    );
  }

  private finish(
    batch: Batch,
    pages: ReadonlyMap<string, ReaderPage>,
    error: unknown,
  ): void {
    // A source may answer after its cancellation; a newer request owns the page.
    if (!this.active.delete(batch)) return;
    for (const page of pages.values()) this.options.store(page);
    for (const waiter of batch.waiters) {
      const page = pages.get(waiter.pageId);
      if (page) waiter.resolve(page);
      else waiter.reject(error ?? new Error(`Page ${waiter.pageId} was not readable`));
    }
    this.pump();
  }
}
