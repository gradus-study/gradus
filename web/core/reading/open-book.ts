// MIT-licensed project file (not derived from DeepTutor sources).
/** One opened book or file: what an interface shows while a student reads it. */
import { onPageAccountLeft } from "../account/recovery-principal";
import type { Source } from "../answer/sources";
import { createStore, type Readable, type Store } from "../store";
import { AttachmentReaderDataSource, decodeLibrarySlidesId, failureOf } from "./attachment-file";
import { decodeReaderAttachmentId, encodeReaderAttachmentId } from "./attachment-id";
import { decodeReaderBookId, encodeReaderBookId } from "./book-id";
import { ExistingApiReaderDataSource } from "./library-book";
import { ReaderPageCache } from "./page-cache";
import { LocalReaderPositionStore, readerUserId } from "./preferences";
import { forgetRead, rememberRead } from "./recent";
import type { ReaderBlock, ReaderBook, ReaderDataSource, ReaderPage } from "./types";

/** `text` is what was read out of the pages; `original` is the pages as they look. */
export type BookView = "text" | "original";

export type ReadingState =
  | { is: "opening"; title: string | null }
  | {
    is: "open"; title: string; page: number;
    /** Null while nobody knows it. */
    pageCount: number | null;
    views: BookView[];
    /** The file behind `original`; without it there are only the images of the pages. */
    file: { url: string; kind: "image" } | { url: string; kind: "pdf"; hasOpeningIndex: boolean } | null;
  }
  | {
    is: "unavailable"; title: string | null;
    /** `deletedOrNotAllowed`: the server does not tell which of the two. */
    why: "deleted" | "deletedOrNotAllowed" | "unreadable" | "tooLarge" | "offline" | "failed"
      | "accountChanged";
    canRetry: boolean;
    /** To save the file although it cannot be shown. */
    downloadUrl: string | null;
  };

/** Pages count from one; null when the book does not say. */
export interface Chapter { title: string; page: number | null; sections: { title: string; page: number | null }[] }
export type Outline =
  | { is: "loading" | "none" | "failed" }
  /** `isPartial`: the book has more entries than are listed. */
  | { is: "ready"; chapters: Chapter[]; isPartial: boolean };

export interface PageContent {
  imageUrl: string | null;
  /** `none`: this page has only its image. The HTML of a block comes cleaned from the server.
   *  `isUnsure`: it may have been misread. */
  text: "loading" | "recognizing" | "none" | "failed" | { blocks: ReaderBlock[]; isUnsure: boolean };
}

export interface Reading {
  bookId: string;
  state: Readable<ReadingState>;
  /** Asked for once somebody follows it. */
  outline: Readable<Outline>;
  /** Loaded while somebody follows it; it is given up when nobody does any more. */
  page(page: number): Readable<PageContent>;
  /** For a jump and for telling which page is in view. The page it moves to is where the book opens
   *  next time; before the book is open, it is where it will open now. */
  goTo(page: number): void;
  /** Open it again after `canRetry`. */
  retry(): void;
  retryPage(page: number): void;
  retryOutline(): void;
  /** Give up what is still under way. Nothing changes after it. */
  close(): void;
}

/** Without `page` it opens where this account stopped reading in this browser. */
export type BookPlace = { bookId: string; page?: number } | Exclude<Source, { kind: "web" }>;

const LOADING: PageContent = { imageUrl: null, text: "loading" };
const NO_PAGE: PageContent = { imageUrl: null, text: "none" };

/** So long the last answer about a book that is being read out holds. */
const LOOK_AGAIN_MS = 5_000;

const isPage = (page: number) => Number.isSafeInteger(page) && page > 0;

function placeOf(at: BookPlace): { bookId: string; page?: number; title: string | null } {
  if ("bookId" in at) return { ...at, title: null };
  const { page, title } = at;
  const bookId = at.kind === "file" ? encodeReaderAttachmentId(at.attachment)
    : encodeReaderBookId(at.library, at.document, at.documentId);
  return { bookId, page, title };
}

/** The one that knows this kind of book. Each reading has its own, so that nothing of it is left for
 *  another account and a book that was just read out is asked for again. */
function sourceOf(bookId: string): ReaderDataSource {
  return decodeReaderAttachmentId(bookId) || decodeLibrarySlidesId(bookId)
    ? new AttachmentReaderDataSource() : new ExistingApiReaderDataSource();
}

/** Where the older interface keeps the position, so that both open the same page. */
function positionOf(bookId: string) {
  const positions = new LocalReaderPositionStore();
  const userId = readerUserId();
  return {
    load(): number | null {
      const page = Number(positions.load(userId, bookId));
      return isPage(page) ? page : null;
    },
    save: (page: number) => positions.save(userId, bookId, String(page)),
  };
}

function whyNot({ failure, unavailable }: ReaderBook) {
  if (failure) return failure;
  return unavailable === "deletedOrHidden" ? "deletedOrNotAllowed" : unavailable;
}

/** Finish `checkAccount()` first: the page where reading stopped belongs to an account. When that
 *  account leaves this page, the book is `unavailable` for good and nothing of it is left to show.
 *  Do not open it again as soon as it says `accountChanged`: `pageAccount()` still names the one who
 *  left. */
export function openBook(at: BookPlace): Reading {
  const { bookId, page: asked, title: knownTitle } = placeOf(at);
  const source = sourceOf(bookId);
  let cache = new ReaderPageCache(source, bookId);
  const position = positionOf(bookId);
  const documentKey = decodeReaderBookId(bookId)?.documentKey;
  const closing = new AbortController();
  const { signal: closed } = closing;

  const state = createStore<ReadingState>({ is: "opening", title: knownTitle });
  let isRecognizing = false;
  let lookedAt = 0;
  let looking: Promise<void> | null = null;
  let hasPageImages = false;
  /** Where to be once it is open. */
  let wanted = asked !== undefined && isPage(asked) ? asked : null;
  /** `goTo` was called meanwhile. */
  let hasMoved = false;
  /** The count that the outline gave. */
  let outlinePages = 0;

  async function open(): Promise<void> {
    let book: ReaderBook;
    try {
      book = await source.getBook(bookId, closed);
    } catch (error) {
      const isBook = decodeReaderAttachmentId(bookId) || documentKey;
      book = { id: bookId, title: "", ...isBook ? { failure: failureOf(error) } : { unavailable: "unreadable" } };
    }
    if (closed.aborted) return;
    // A document without a title of its own is named by its path in the library.
    const title = (book.title === documentKey ? documentKey.split("/").pop() : book.title) || knownTitle;
    const why = whyNot(book);
    if (why) {
      if (why === "deleted" || why === "deletedOrNotAllowed") forgetRead(bookId);
      state.set({
        is: "unavailable", title, why,
        canRetry: Boolean(book.failure), downloadUrl: book.fileUrl ?? null,
      });
      return;
    }
    const isOnePage = book.fileView === "image" || book.fileView === "text";
    const known = isOnePage ? 1 : Math.max(book.pageCount ?? 0, outlinePages) || null;
    const within = (number: number) => Math.min(number, known ?? Infinity);
    // Only a source may name a page past the count that was recorded for the book.
    const page = isOnePage ? 1
      : wanted === null ? within(position.load() ?? 1) : hasMoved ? within(wanted) : wanted;
    isRecognizing = book.isRecognizing === true;
    lookedAt = Date.now();
    // The server draws the pages of a PDF only.
    hasPageImages = Boolean(source.presentsFiles || book.originalPdfUrl);
    const hasText = !source.presentsFiles || book.fileView === "text";
    state.set({
      is: "open", title: title ?? "", page,
      pageCount: known && Math.max(known, page),
      views: [...hasText ? ["text" as const] : [], ...hasPageImages && book.fileView !== "text" ? ["original" as const] : []],
      file: book.originalPdfUrl
        ? { url: book.originalPdfUrl, kind: "pdf", hasOpeningIndex: book.hasOpeningIndex === true }
        : book.fileView === "image" && book.fileUrl ? { url: book.fileUrl, kind: "image" } : null,
    });
    if (hasMoved) position.save(page);
    if (documentKey) rememberRead(bookId, title ?? "");
    for (const one of pages.values()) one.load();
  }

  /** What is kept of the pages without text is of no use any more once all have been read out. */
  async function lookIfRead(): Promise<void> {
    try {
      const isStill = await source.isStillRecognizing?.(bookId, closed);
      lookedAt = Date.now();
      if (isStill) return;
      isRecognizing = false;
      cache = new ReaderPageCache(source, bookId);
    } catch {
      // Nobody could say; the next look asks again.
    }
  }

  const pages = new Map<number, ReturnType<typeof createPage>>();
  function createPage(number: number) {
    const content = createStore(LOADING);
    let followers = 0;
    let loading: AbortController | null = null;
    /** `isEarly`: it was asked for while the book was still being read out. */
    const show = ({ imageUrl, quality, blocks, reflowPending }: ReaderPage, isEarly: boolean) => content.set({
      imageUrl: hasPageImages ? imageUrl : null,
      text: reflowPending ? "loading"
        : quality !== "missing" ? { blocks, isUnsure: quality === "low" }
          : isEarly ? "recognizing" : "none",
    });
    async function read(signal: AbortSignal, isAgain: boolean): Promise<void> {
      const id = String(number);
      try {
        if (isAgain) {
          if (isRecognizing && Date.now() - lookedAt >= LOOK_AGAIN_MS) {
            await (looking ??= lookIfRead().finally(() => { looking = null; }));
          }
          if (signal.aborted) return;
          cache.forget(id);
        }
        const [from, isEarly] = [cache, isRecognizing];
        const page = await from.load(id);
        if (signal.aborted) return;
        show(page, isEarly);
        if (!page.reflowPending) return;
        const read = await from.loadReflow(id, signal);
        if (!signal.aborted) show(read, isEarly);
      } catch {
        if (!signal.aborted) content.set({ ...content.get(), text: "failed" });
      }
    }
    function load(again = false): void {
      const { text } = content.get();
      const isSettled = text === "none" || typeof text === "object";
      if (!followers || closed.aborted || state.get().is !== "open") return;
      if (loading ? !again : isSettled) return;
      loading?.abort();
      const mine = loading = new AbortController();
      content.set({ ...content.get(), text: "loading" });
      void read(mine.signal, text === "recognizing").finally(() => {
        if (loading === mine) loading = null;
      });
    }
    function leave(): void {
      loading?.abort();
      loading = null;
    }
    const readable: Readable<PageContent> = {
      get: content.get,
      subscribe(listener) {
        const stop = content.subscribe(listener);
        followers += 1;
        load();
        let isOver = false;
        return () => {
          if (isOver) return;
          isOver = true;
          stop();
          followers -= 1;
          if (!followers) leave();
        };
      },
    };
    function clear(): void {
      leave();
      content.set(NO_PAGE);
    }
    return { readable, load, leave, clear };
  }
  const pageAt = (number: number) => {
    const known = pages.get(number) ?? createPage(number);
    pages.set(number, known);
    return known;
  };

  const outline: Store<Outline> = createStore<Outline>({ is: "loading" });
  let hasAskedForOutline = false;
  async function readOutline(): Promise<void> {
    hasAskedForOutline = true;
    outline.set({ is: "loading" });
    const found = await source.getTocCatalog?.(bookId, closed).catch(() => null);
    if (closed.aborted) return;
    if (!found) {
      outline.set({ is: source.tocCatalogFailed?.(bookId) ? "failed" : "none" });
      return;
    }
    outline.set({
      is: "ready", isPartial: found.truncated,
      chapters: found.chapters.map(({ title, startPage, sections }) => ({
        title, page: startPage, sections: sections.map(({ title: name, page }) => ({ title: name, page })),
      })),
    });
    outlinePages = found.pageCount ?? 0;
    const now = state.get();
    if (now.is === "open" && outlinePages > (now.pageCount ?? 0)) {
      state.set({ ...now, pageCount: Math.max(outlinePages, now.page) });
    }
  }

  function close(): void {
    stopListening();
    closing.abort();
    for (const one of pages.values()) one.leave();
    source.dispose?.();
  }
  const stopListening = onPageAccountLeft(() => {
    close();
    for (const one of pages.values()) one.clear();
    outline.set({ is: "none" });
    state.set({
      is: "unavailable", title: null, why: "accountChanged", canRetry: false, downloadUrl: null,
    });
  });
  void open();
  return {
    bookId,
    state,
    outline: {
      get: outline.get,
      subscribe(listener) {
        const stop = outline.subscribe(listener);
        if (!hasAskedForOutline && !closed.aborted) void readOutline();
        return stop;
      },
    },
    page: (page) => pageAt(page).readable,
    goTo(page) {
      if (!isPage(page) || closed.aborted) return;
      const now = state.get();
      if (now.is !== "open") {
        wanted = page;
        hasMoved = true;
        return;
      }
      const target = Math.min(page, now.pageCount ?? Infinity);
      if (target === now.page) return;
      state.set({ ...now, page: target });
      position.save(target);
    },
    retry() {
      const now = state.get();
      if (closed.aborted || now.is !== "unavailable" || !now.canRetry) return;
      state.set({ is: "opening", title: now.title });
      void open();
    },
    retryPage: (page) => pageAt(page).load(true),
    retryOutline() {
      if (!closed.aborted && outline.get().is === "failed") void readOutline();
    },
    close,
  };
}
