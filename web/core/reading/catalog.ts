// MIT-licensed project file (not derived from DeepTutor sources).

import type {
  ReaderCatalogChapter,
  ReaderCatalogToc,
  ReaderPageRef,
  ReaderToc,
} from "./types";

/** One row of the catalog endpoint before it is grouped into two levels. */
interface CatalogEntry {
  title: string;
  level: 1 | 2;
  startPage: number | null;
  endPage: number | null;
}

/**
 * Builds the reader's chapter tree from `GET /knowledge-bases/{kb}/book-catalog`.
 *
 * The endpoint returns a flat, document-ordered list where level 1 is a
 * chapter and level 2 is a section. The drawer needs exactly two levels, and
 * the reading column still needs its page order, so this class turns one
 * payload into both: the `ReaderToc.pages` the column renders and the catalog
 * tree carried beside them.
 *
 * Every read is defensive. A payload the route cannot answer (`source:
 * "none"`, an empty or unusable list) returns null so the drawer can show its
 * empty state instead of an error. `tree_catalog` and `pdf_outline` are both
 * catalog answers; only the build source differs. A truncated payload still
 * yields its tree, flagged so the drawer can mark the list as partial.
 */
export class ReaderBookCatalog {
  /** Catalog build sources this reader can render. */
  static readonly SOURCES = new Set(["tree_catalog", "pdf_outline"]);

  static fromPayload(payload: unknown): ReaderCatalogToc | null {
    if (!payload || typeof payload !== "object") return null;
    const row = payload as Record<string, unknown>;
    if (!ReaderBookCatalog.SOURCES.has(ReaderBookCatalog.text(row.source))) return null;
    const sections = Array.isArray(row.sections) ? row.sections : [];
    const entries: CatalogEntry[] = [];
    for (const section of sections) {
      const entry = ReaderBookCatalog.entryOf(section);
      if (entry) entries.push(entry);
    }
    if (entries.length === 0) return null;
    return {
      chapters: ReaderBookCatalog.group(entries),
      truncated: row.truncated === true,
      pageCount: ReaderBookCatalog.positiveInteger(row.page_count),
    };
  }

  /**
   * The reading column's pages with the chapter tree beside them.
   *
   * The pages stay 1..N so the reading column, the page counter and the
   * citation extension keep working exactly as they do without a catalog.
   * `minimumPages` keeps the list as long as the metadata first paint already
   * made it when the catalog arrives late.
   */
  static toToc(
    bookId: string,
    catalog: ReaderCatalogToc,
    minimumPages = 0,
  ): ReaderToc {
    const count = Math.max(
      1,
      minimumPages,
      catalog.pageCount ?? 0,
      ReaderBookCatalog.lastPage(catalog),
    );
    const pages: ReaderPageRef[] = Array.from({ length: count }, (_, index) => ({
      id: String(index + 1),
      title: "",
      chapterId: "",
      chapterTitle: "",
      index,
    }));
    return { bookId, pages, catalog };
  }

  /**
   * The level-1 chapter whose page range contains `page`, or null in a gap.
   *
   * Ranges are inclusive on both ends and come from the catalog, so a page
   * before the first chapter or between two chapters (the front matter, a
   * blank scan) names no chapter rather than the nearest one. A missing end
   * means the chapter stops before the next one starts; in a complete catalog
   * the last chapter runs to the end of the book, and in a truncated one its
   * open range claims no page at all.
   */
  static currentChapter(
    catalog: ReaderCatalogToc | null | undefined,
    page: number | null,
  ): ReaderCatalogChapter | null {
    if (!catalog || page === null || !Number.isSafeInteger(page) || page < 1) {
      return null;
    }
    for (let index = 0; index < catalog.chapters.length; index++) {
      const chapter = catalog.chapters[index];
      if (!chapter.title || chapter.startPage === null) continue;
      if (page < chapter.startPage) continue;
      const end = ReaderBookCatalog.endOf(catalog, index);
      // A truncated catalog can end in an open chapter whose close it never
      // saw. That chapter owns no page the list cannot prove, so claiming one
      // would put the wrong `aria-current` in the drawer.
      if (end === null || page > end) continue;
      return chapter;
    }
    return null;
  }

  /**
   * The last page a chapter owns, or null when even that is unknown.
   *
   * An explicit `end_page` wins. A catalog that leaves it null is saying the
   * chapter has no known close, not that it never ends: it stops just before
   * the next chapter's start, and in a complete catalog the final chapter
   * runs to the book's end. A truncated catalog never saw the close of its
   * last chapter, so the final range stays open: returning `pageCount` (or
   * infinity) would claim the clipped pages belong to that chapter.
   */
  private static endOf(
    catalog: ReaderCatalogToc,
    index: number,
  ): number | null {
    const chapters = catalog.chapters;
    const explicit = chapters[index].endPage;
    if (explicit !== null) return explicit;
    for (let next = index + 1; next < chapters.length; next++) {
      const start = chapters[next].startPage;
      if (start !== null) return start - 1;
    }
    if (catalog.truncated) return null;
    // The last chapter runs to the book's end. When the catalog does not
    // report a page count, the reading page list is the only bound callers
    // have, so leave the range open rather than inventing one here.
    return catalog.pageCount ?? Number.POSITIVE_INFINITY;
  }

  private static entryOf(value: unknown): CatalogEntry | null {
    if (!value || typeof value !== "object") return null;
    const row = value as Record<string, unknown>;
    const title = ReaderBookCatalog.text(row.title);
    const level = Number(row.level);
    if (!title || (level !== 1 && level !== 2)) return null;
    return {
      title,
      level,
      startPage: ReaderBookCatalog.positiveInteger(row.start_page),
      endPage: ReaderBookCatalog.positiveInteger(row.end_page),
    };
  }

  /** Group the flat list: each level-1 row opens a chapter, level 2 follows it. */
  private static group(entries: readonly CatalogEntry[]): ReaderCatalogChapter[] {
    const chapters: ReaderCatalogChapter[] = [];
    let current: ReaderCatalogChapter | null = null;
    for (const entry of entries) {
      if (entry.level === 1) {
        current = {
          id: `catalog-chapter-${chapters.length}`,
          title: entry.title,
          startPage: entry.startPage,
          endPage: entry.endPage,
          sections: [],
        };
        chapters.push(current);
        continue;
      }
      // A section before the first chapter still belongs in the drawer; it
      // sits in one untitled group so the tree never loses an entry.
      if (!current) {
        current = {
          id: `catalog-chapter-${chapters.length}`,
          title: "",
          startPage: null,
          endPage: null,
          sections: [],
        };
        chapters.push(current);
      }
      const index = current.sections.length;
      current.sections.push({
        id: `${current.id}-section-${index}`,
        title: entry.title,
        page: entry.startPage,
      });
    }
    return chapters;
  }

  private static lastPage(catalog: ReaderCatalogToc): number {
    let last = 0;
    for (const chapter of catalog.chapters) {
      for (const page of [chapter.endPage, chapter.startPage]) {
        if (page !== null && page > last) last = page;
      }
      for (const section of chapter.sections) {
        if (section.page !== null && section.page > last) last = section.page;
      }
    }
    return last;
  }

  private static text(value: unknown): string {
    return typeof value === "string" ? value.trim() : "";
  }

  private static positiveInteger(value: unknown): number | null {
    const number = typeof value === "number" ? value : Number(value);
    return Number.isSafeInteger(number) && number > 0 ? number : null;
  }
}
