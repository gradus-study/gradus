// MIT-licensed project file (not derived from DeepTutor sources).

/**
 * URL state for the chat side panel's reader tab.
 *
 * The full-screen reader owns `/learning/reader/<book>?page=…`. The side panel
 * is a tab inside a conversation, so it writes its own query keys instead of
 * changing the route:
 *
 *   readerBook   encoded reader book id (see `book-id.ts`)
 *   readerPage   the page currently shown
 *   readerCited  the page the citation opened
 *   readerSource optional adapter override (`synth` for the demo source)
 *
 * All other query parameters are preserved, so a shared link keeps its
 * workspace scope and any conversation-specific state.
 */
export interface ReaderTabTarget {
  bookId: string;
  pageId: string;
  citedPageId?: string | null;
  /** Adapter override; `synth` selects the synthetic demo book. */
  source?: string | null;
  /** Human label for the tab strip and view transitions. */
  label?: string | null;
}

export const READER_SIDEBAR_BOOK_PARAM = "readerBook";
export const READER_SIDEBAR_PAGE_PARAM = "readerPage";
export const READER_SIDEBAR_CITED_PARAM = "readerCited";
export const READER_SIDEBAR_SOURCE_PARAM = "readerSource";

function searchParamsOf(search: string): URLSearchParams {
  return new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
}

/** Read a side-panel reader target from a query string, or null without one. */
export function readSidebarReaderState(
  search?: string | null,
): ReaderTabTarget | null {
  const locationSearch =
    search ?? (typeof window === "undefined" ? "" : window.location.search);
  const params = searchParamsOf(locationSearch);
  const bookId = params.get(READER_SIDEBAR_BOOK_PARAM)?.trim();
  if (!bookId) return null;
  const pageId =
    params.get(READER_SIDEBAR_PAGE_PARAM)?.trim() ||
    params.get(READER_SIDEBAR_CITED_PARAM)?.trim() ||
    "";
  return {
    bookId,
    pageId,
    citedPageId: params.get(READER_SIDEBAR_CITED_PARAM)?.trim() || pageId || null,
    source: params.get(READER_SIDEBAR_SOURCE_PARAM)?.trim() || params.get("source")?.trim() || null,
  };
}

function writeSearch(search: string): void {
  if (typeof window === "undefined") return;
  const url = new URL(window.location.href);
  url.search = search;
  window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}${url.hash}`);
}

/** Store the open side-panel reader in the address bar. */
export function writeSidebarReaderState(target: ReaderTabTarget | null): void {
  if (typeof window === "undefined") return;
  const params = new URLSearchParams(window.location.search);
  for (const key of [
    READER_SIDEBAR_BOOK_PARAM,
    READER_SIDEBAR_PAGE_PARAM,
    READER_SIDEBAR_CITED_PARAM,
    READER_SIDEBAR_SOURCE_PARAM,
  ]) {
    params.delete(key);
  }
  if (target?.bookId) {
    params.set(READER_SIDEBAR_BOOK_PARAM, target.bookId);
    if (target.pageId?.trim()) params.set(READER_SIDEBAR_PAGE_PARAM, target.pageId.trim());
    if (target.citedPageId?.trim()) {
      params.set(READER_SIDEBAR_CITED_PARAM, target.citedPageId.trim());
    }
    if (target.source?.trim()) params.set(READER_SIDEBAR_SOURCE_PARAM, target.source.trim());
  }
  writeSearch(params.toString());
}

export function clearSidebarReaderState(): void {
  writeSidebarReaderState(null);
}
