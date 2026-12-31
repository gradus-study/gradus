// MIT-licensed project file (not derived from DeepTutor sources).

/**
 * The reader's data contract.
 *
 * The book API does not serve this shape yet. The minimal reader already
 * consumes it through an adapter so the UI does not know whether a page came
 * from the current book payload, a page image, or the synthetic demo source.
 */

/** Whether the reflowed HTML for a page is safe to present. */
export type ReaderPageQuality = "ok" | "low" | "missing";

export interface ReaderBook {
  id: string;
  title: string;
  authors?: string[];
  language?: string;
  /**
   * Raw-file URL when the book's source document is a PDF.
   *
   * The original view renders this file with PDF.js instead of the server's
   * page images. Non-PDF books (and sources that cannot name a raw file) leave
   * it null, and the existing page-image presentation stays in charge.
   */
  originalPdfUrl?: string | null;
  /** That address sends the PDF with a list of its pages, so few and larger parts open it. */
  hasOpeningIndex?: boolean;
  /** How a file is shown; set only by a source that `presentsFiles`. */
  fileView?: ReaderFileView;
  /**
   * `getPage` has a server-rendered image of each page of this file's PDF. The
   * reader shows it until PDF.js, which first walks the whole page tree of a
   * long document, has painted the same page.
   */
  hasPageImages?: boolean;
  /** The file itself, for downloading when it cannot be shown. */
  fileUrl?: string;
  /**
   * Why there is nothing to read: the file is gone, the server does not say
   * whether it is gone or closed to this learner, or it exists but cannot be
   * shown here, perhaps only because it is too large. The reader says so instead of listing pages.
   */
  unavailable?: "deleted" | "deletedOrHidden" | "unreadable" | "tooLarge";
  /** The server could not be asked or could not answer now; it says nothing about the file. */
  failure?: "offline" | "failed";
  /** Null or absent while nobody knows it. */
  pageCount?: number | null;
  /** The text of its pages is still being read out of the file. */
  isRecognizing?: boolean;
}

/** The one view a file has: a PDF document, a picture, or plain text. */
export type ReaderFileView = "pdf" | "image" | "text";

/** A page's identity without its content. */
export interface ReaderPageRef {
  id: string;
  title: string;
  chapterId: string;
  chapterTitle: string;
  /** Zero-based position in the whole book. */
  index: number;
}

/** One level-2 entry of the catalog tree (a section inside a chapter). */
export interface ReaderCatalogSection {
  id: string;
  title: string;
  /** 1-based page the entry opens, or null for a section-located document. */
  page: number | null;
}

/** One level-1 entry of the catalog tree, with the sections it owns. */
export interface ReaderCatalogChapter {
  id: string;
  title: string;
  /** 1-based first page, or null for a section-located (Markdown) document. */
  startPage: number | null;
  /** 1-based last page, inclusive; null when the catalog does not know it. */
  endPage: number | null;
  sections: ReaderCatalogSection[];
}

/**
 * The two-level chapter tree the reader drawer shows.
 *
 * `chapters` is exactly two levels: a chapter row, then its section rows. A
 * section-located document keeps its titles in one untitled chapter because
 * the backend reports every Markdown heading as level 2.
 */
export interface ReaderCatalogToc {
  chapters: ReaderCatalogChapter[];
  /** The backend clipped the tree; the drawer marks the list as partial. */
  truncated: boolean;
  /** The page count the catalog itself proves, or null without pages. */
  pageCount: number | null;
}

export interface ReaderToc {
  bookId: string;
  /** The reading column's page order, independent of the drawer. */
  pages: ReaderPageRef[];
  /**
   * `pages` is the whole document. Without it a page list may be short, and a
   * citation past its end extends it.
   */
  complete?: boolean;
  /** Present only when the chapter catalog answered. */
  catalog?: ReaderCatalogToc | null;
}

/** One reflowed block. `html` is trusted server-rendered book HTML. */
export interface ReaderBlock {
  id: string;
  html: string;
}

export interface ReaderPage extends ReaderPageRef {
  bookId: string;
  quality: ReaderPageQuality;
  /** Empty for a page with no reflowed version. */
  blocks: ReaderBlock[];
  /** Absolute or same-origin URL for the original page image. */
  imageUrl: string | null;
  /**
   * The source has not been asked for this page's reflow yet, so `quality`
   * and `blocks` only describe the page image. Absent once it has answered.
   */
  reflowPending?: boolean;
}

/** Identity of one user-visible open; effect replays must reuse the same token. */
export type ReaderOpenLifecycleToken = symbol;

export interface ReaderDataSource {
  /**
   * Shows files as they are, not library books: no reflow, chapter tree or
   * catalogue entry, so the reader offers none of them.
   */
  readonly presentsFiles?: boolean;
  /**
   * Marks a reader open lifecycle. Repeated setup with the same token joins
   * its request; a new token invalidates metadata from the prior open.
   */
  beginOpen?(bookId: string, lifecycle: ReaderOpenLifecycleToken): void;
  /** A file's name, known before `getBook` answers. */
  fileName?(bookId: string): string;
  getBook(bookId: string, signal?: AbortSignal): Promise<ReaderBook>;
  /** The reading pages the column paints; never waits for the catalog. */
  getToc(bookId: string): Promise<ReaderToc>;
  /**
   * The chapter catalog that upgrades the drawer once it arrives.
   *
   * Optional because a source can have no separate catalog (the synthetic
   * demo) or can only answer with pages. The reader asks for it when the
   * drawer can show it, never in front of `getToc`. `signal` aborts the
   * request when the reader switches to another book, so the client stops
   * waiting for that answer. The backend's shared build keeps running; the
   * next reader of the same book joins it instead of rebuilding.
   */
  getTocCatalog?(
    bookId: string,
    signal?: AbortSignal,
  ): Promise<ReaderCatalogToc | null>;
  /**
   * Whether the last catalog attempt failed in a way a retry can fix.
   *
   * Optional beside `getTocCatalog`. Only a timeout, a network error, a 429
   * and a 5xx qualify. The drawer renders its inline retry only when the
   * source says the attempt failed this way, never when the book answered
   * that it has no catalog or when the endpoint refused it permanently.
   */
  tocCatalogFailed?(bookId: string): boolean;
  /**
   * Whether the endpoint refused the catalog and will answer the same way.
   *
   * Optional beside `getTocCatalog`. A permanent miss (404/409/422 and other
   * 4xx) is the book's answer that no catalog exists: the drawer shows its
   * empty state without a retry and does not ask again when it reopens.
   */
  tocCatalogPermanent?(bookId: string): boolean;
  /** The page as soon as it can be shown; never waits for a slow reflow. */
  getPage(bookId: string, pageId: string): Promise<ReaderPage>;
  /**
   * The settled reflows of consecutive pages, by page id, for pages `getPage`
   * marked `reflowPending`. At most `REFLOW_BATCH_PAGES` ids per call.
   *
   * `quality: "missing"` is the source's answer that no reflow exists. A page
   * that could not be read is absent and a request that failed rejects, so
   * nobody remembers either as an answer.
   */
  getReflowPages?(
    bookId: string,
    pageIds: readonly string[],
    signal?: AbortSignal,
  ): Promise<ReadonlyMap<string, ReaderPage>>;
  /** Ask the server again whether the text of the pages is still being read out. */
  isStillRecognizing?(bookId: string, signal?: AbortSignal): Promise<boolean>;
  /** Let go of what the browser keeps for it. */
  dispose?(): void;
}
