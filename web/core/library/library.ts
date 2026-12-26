// MIT-licensed project file (not derived from DeepTutor sources).
/** The books a student can open: the shelf, finding a book, and keeping a file that was sent. */
import {
  onPageAccountLeft, onRecoveryPrincipalChange, recoveryPrincipal,
} from "../account/recovery-principal";
import { failureOf } from "../reading/attachment-file";
import { onRecentBooksChange, recentBooks, type RecentBook } from "../reading/recent";
import { createStore, type Readable } from "../store";
import { readCatalogue, type Book, type Part, type Row } from "./catalogue";
import { keepFile, type Kept, type SentFile } from "./keep";

export type { Book, Kept, RecentBook, SentFile };

export interface Shelf {
  mine: Book[];
  shared: Book[];
  /** How many more are being taken in and cannot be opened yet; with them the shelf is not empty. */
  comingBooks: number;
  /** The one read last comes first. Empty when nothing is known. */
  recent: RecentBook[];
  /** False: no list has come yet, so nobody knows whether there are books. */
  isLoaded: boolean;
  isLoading: boolean;
  /** The books are from before: the last time the list was asked for, it did not come. */
  isOld: boolean;
  hasMore: boolean;
  /** Names of the libraries that could not be read. What was known of their books is still listed;
   *  do not say that they are empty. */
  unreadLibraries: string[];
  /** Why the last loading did not work. It is tried again when the connection is back. */
  problem: "offline" | "failed" | null;
}

export interface Found {
  /** The best match first. */
  books: Book[];
  /** More books match than are listed. */
  hasMore: boolean;
  /** Names of the libraries where nobody could look. */
  unreadLibraries: string[];
}

export class FindError extends Error {
  constructor(readonly why: "offline" | "failed") {
    super(`Finding books: ${why}`);
    this.name = "FindError";
  }
}

export interface Library {
  /** Loaded once somebody follows it. */
  shelf: Readable<Shelf>;
  loadMore(): Promise<void>;
  /** Read again as much as is listed. The list stays meanwhile. */
  refresh(): Promise<void>;
  /** Looks in titles, authors and file names, not in the text. The next search gives up this one,
   *  which then throws an `AbortError`; any other failure is a `FindError`. The answer is the
   *  interface's own: drop it when the account leaves (`onPageAccountLeft`). */
  find(words: string, signal?: AbortSignal): Promise<Found>;
  /** Put a file of a conversation into the student's own library. A file that is there already is
   *  not put there twice, so it can be tried again. When the account leaves or this is closed, it
   *  throws an `AbortError`; the file may be there or not. */
  keep(file: SentFile): Promise<Kept>;
  /** Give up what is still under way. Nothing changes after it. */
  close(): void;
}

/** The most the server takes at once. */
const MOST_ROWS = 200;
const PART = 100;
/** So often a list that changes while it is read is read again from the start. */
const MOST_RESTARTS = 3;
const LONGEST_SEARCH = 200;

const NOTHING = {
  mine: [], shared: [], comingBooks: 0, isLoaded: false, isLoading: false, isOld: false, hasMore: false,
  unreadLibraries: [], problem: null,
};

/** Finish `checkAccount()` first: what was read last belongs to an account. When that account leaves
 *  this page the shelf is empty at once, and the books of the next one are loaded by themselves. */
export function createLibrary(): Library {
  const shelf = createStore<Shelf>({ ...NOTHING, recent: recentBooks() });
  const change = (to: Partial<Shelf>) => shelf.set({ ...shelf.get(), ...to });
  let rows: Row[] = [];
  let total = 0;
  /** Known earlier, of libraries that cannot be read now. */
  let kept: Row[] = [];
  let followers = 0;
  let loading: { isMore: boolean; work: Promise<void>; giveUp: AbortController } | null = null;
  let finding: AbortController | null = null;
  let keeping = new AbortController();
  let isClosed = false;

  function show({ unread }: Part): void {
    const all = [...rows, ...kept];
    const books = [...new Map(all.flatMap(({ book }) => book ? [[book.id, book]] : [])).values()];
    change({
      comingBooks: all.filter(({ isComing }) => isComing).length,
      mine: books.filter(({ isMine }) => isMine), shared: books.filter(({ isMine }) => !isMine),
      isLoaded: true, isLoading: false, isOld: false, hasMore: rows.length < total,
      unreadLibraries: unread.map(({ name }) => name), problem: null,
    });
  }

  /** The first `count` rows, or all when there are fewer. It goes on after `before`, the start of a
   *  list of `expected` rows. */
  async function readFrom(before: Row[], expected: number, count: number, signal: AbortSignal): Promise<Part> {
    let all = before;
    for (let restarts = 0; ;) {
      // The last row that is known comes once more. When it is another one, books were added or
      // deleted before it, and what follows would leave one out.
      const last = all.at(-1);
      const offset = last ? all.length - 1 : 0;
      const part = await readCatalogue({ offset, limit: Math.min(MOST_ROWS, count - offset) }, signal);
      const isSameList = !last || part.total === expected && part.rows[0]?.id === last.id;
      if (!isSameList && restarts < MOST_RESTARTS) {
        restarts += 1;
        all = [];
        continue;
      }
      // A list that never keeps still is taken as it is; the next refresh puts it right.
      all = [...all.slice(0, offset), ...part.rows];
      expected = part.total;
      if (all.length >= Math.min(count, expected)) return { ...part, rows: all };
      if (all.length <= offset + (last ? 1 : 0)) return { ...part, rows: all, total: all.length };
    }
  }

  function load(isMore: boolean): Promise<void> {
    // Whoever asked for more gets it although this one takes its place.
    const count = Math.max(rows.length + (isMore || loading?.isMore ? PART : 0), PART);
    loading?.giveUp.abort();
    const giveUp = new AbortController();
    const { signal } = giveUp;
    async function read(): Promise<void> {
      try {
        // What comes next fits only to a list that is still as it was.
        const canGoOn = isMore && !shelf.get().isOld;
        const part = await readFrom(canGoOn ? rows : [], total, count, signal);
        const isUnread = ({ library }: Row) => part.unread.some(({ id }) => id === library);
        kept = [...rows, ...kept].filter(isUnread);
        ({ rows, total } = part);
        show(part);
      } catch (error) {
        if (signal.aborted) return;
        const { isLoaded, isOld } = shelf.get();
        change({ isLoading: false, isOld: isOld || isLoaded && !isMore, problem: failureOf(error) });
      } finally {
        if (loading?.giveUp === giveUp) loading = null;
      }
    }
    change({ isLoading: true });
    const work = read();
    loading = { isMore, work, giveUp };
    return work;
  }
  const refresh = async () => {
    if (!isClosed) await load(false);
  };
  async function loadMore(): Promise<void> {
    if (loading?.isMore) return loading.work;
    while (loading) await loading.work;
    if (!isClosed && shelf.get().hasMore) await load(true);
  }

  async function find(words: string, signal?: AbortSignal): Promise<Found> {
    finding?.abort();
    const mine = finding = new AbortController();
    if (isClosed) mine.abort();
    const giveUp = () => mine.abort();
    if (signal?.aborted) giveUp();
    signal?.addEventListener("abort", giveUp, { once: true });
    mine.signal.throwIfAborted();
    const asked = words.trim().slice(0, LONGEST_SEARCH);
    if (!asked) return { books: [], hasMore: false, unreadLibraries: [] };
    try {
      const { rows: found, total: all, unread } = await readCatalogue({ words: asked, limit: PART }, mine.signal);
      return {
        books: found.flatMap(({ book }) => book ?? []), hasMore: all > found.length,
        unreadLibraries: unread.map(({ name }) => name),
      };
    } catch (error) {
      mine.signal.throwIfAborted();
      throw new FindError(failureOf(error));
    } finally {
      signal?.removeEventListener("abort", giveUp);
    }
  }

  function giveUpAll(): void {
    loading?.giveUp.abort();
    loading = null;
    finding?.abort();
    keeping.abort();
  }
  const tryAgain = () => {
    if (shelf.get().problem) void refresh();
  };
  window.addEventListener("online", tryAgain);
  const stops = [
    () => window.removeEventListener("online", tryAgain),
    onRecentBooksChange(() => change({ recent: recentBooks() })),
    onPageAccountLeft(() => {
      giveUpAll();
      keeping = new AbortController();
      [rows, kept, total] = [[], [], 0];
      shelf.set({ ...NOTHING, recent: [] });
    }),
    onRecoveryPrincipalChange(() => {
      if (!recoveryPrincipal()) return;
      change({ recent: recentBooks() });
      if (followers && !shelf.get().isLoaded && !loading) void refresh();
    }),
  ];

  return {
    shelf: {
      get: shelf.get,
      subscribe(listener) {
        const stop = shelf.subscribe(listener);
        followers += 1;
        if (!shelf.get().isLoaded && !loading) void refresh();
        let isOver = false;
        return () => {
          if (isOver) return;
          isOver = true;
          stop();
          followers -= 1;
        };
      },
    },
    loadMore,
    refresh,
    find,
    async keep(file) {
      const { signal } = keeping;
      const answer = await keepFile(file, signal);
      signal.throwIfAborted();
      if ("bookId" in answer) void refresh();
      return answer;
    },
    close() {
      isClosed = true;
      giveUpAll();
      for (const stop of stops) stop();
    },
  };
}
