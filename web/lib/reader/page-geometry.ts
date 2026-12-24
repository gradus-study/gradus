// MIT-licensed project file (not derived from DeepTutor sources).

/**
 * The size, in CSS pixels, at which a page image was last laid out.
 *
 * Reader page images are rendered server-side and their URL carries no size
 * hint. Without a reserved ratio a page is zero-height until its image decodes,
 * so lazy loading one page moves every page below it. Remembering the first
 * decoded size lets placeholders keep the page's shape across a remount.
 */
export interface ReaderPageGeometry {
  width: number;
  height: number;
}

/** A4 portrait, the shape most PDF pages are rendered at. */
const DEFAULT_PAGE_GEOMETRY: ReaderPageGeometry = { width: 1000, height: 1414 };

const pageGeometry = new Map<string, ReaderPageGeometry>();
const bookGeometry = new Map<string, ReaderPageGeometry>();
const listeners = new Set<() => void>();

function publish(): void {
  for (const listener of listeners) listener();
}

export function subscribePageGeometry(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function pageGeometryKey(bookId: string, pageId: string): string {
  return `${bookId}\u0000${pageId}`;
}

/**
 * Records a decoded page image and, for the first page of a book, the book's
 * default shape. PDF pages in one book almost always share an aspect ratio, so
 * that default immediately improves every not-yet-loaded placeholder.
 */
export function rememberPageGeometry(
  bookId: string,
  pageId: string,
  width: number,
  height: number,
): ReaderPageGeometry | null {
  if (
    !Number.isFinite(width) ||
    !Number.isFinite(height) ||
    width <= 0 ||
    height <= 0
  ) {
    return null;
  }
  const geometry = { width: Math.round(width), height: Math.round(height) };
  const previous = pageGeometry.get(pageGeometryKey(bookId, pageId));
  if (
    previous?.width === geometry.width &&
    previous.height === geometry.height &&
    bookGeometry.has(bookId)
  ) {
    return previous;
  }
  pageGeometry.set(pageGeometryKey(bookId, pageId), geometry);
  if (!bookGeometry.has(bookId)) bookGeometry.set(bookId, geometry);
  publish();
  return geometry;
}

/**
 * The exact size if this page has been decoded, otherwise the book's first
 * page size, otherwise A4. Callers use it as a CSS `aspect-ratio`, never as a
 * fixed height: the page still fills the reader column at any viewport width.
 */
export function pageGeometryFor(bookId: string, pageId: string): ReaderPageGeometry {
  return (
    pageGeometry.get(pageGeometryKey(bookId, pageId)) ??
    bookGeometry.get(bookId) ??
    DEFAULT_PAGE_GEOMETRY
  );
}

/** Test isolation: geometry is deliberately process-wide in the browser. */
export function resetPageGeometryCache(): void {
  pageGeometry.clear();
  bookGeometry.clear();
  publish();
}
