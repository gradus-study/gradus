// MIT-licensed project file (not derived from DeepTutor sources).

import { KnowledgeCatalogClient } from "./catalog-api";
import {
  CatalogQuery,
  KnowledgeCatalog,
  LibraryPermissions,
} from "./catalog-model";

/** One catalogue row as the command palette shows it. */
export interface CatalogSearchHit {
  /** Stable list identity for the row. */
  id: string;
  /** The reader route id, already encoded by `LibraryPermissions`. */
  bookId: string;
  title: string;
  /** Authors and library, in one quiet line; null when the row has neither. */
  detail: string | null;
}

/**
 * The palette's narrow read of the book catalogue.
 *
 * It uses the same client and the same readability rules as the knowledge
 * page, so a search result can always be opened in the reader and the palette
 * never grows a second catalogue model. Permission filtering stays on the
 * server: this only asks `GET /api/kb-catalog/books` with a search term.
 */
export class KnowledgeCatalogSearch {
  static readonly DEFAULT_LIMIT = 6;

  static async books(
    search: string,
    options: { limit?: number; signal?: AbortSignal } = {},
  ): Promise<CatalogSearchHit[]> {
    const limit = Math.max(1, Math.trunc(options.limit ?? this.DEFAULT_LIMIT));
    const response = await KnowledgeCatalogClient.list(
      new CatalogQuery({ search, limit }),
      options.signal,
    );
    const catalog = KnowledgeCatalog.fromResponse(response, {
      isAdmin: false,
    });
    // There is no single-library view here, so the row's own library name is
    // the one the reader id resolves with.
    const permissions = new LibraryPermissions(null, false);
    return catalog.items.flatMap((book) => {
      const bookId = permissions.readerBookId(book);
      if (!bookId) return [];
      const title =
        book.displayLabel?.trim() || book.title.trim() || book.fileName;
      const detail = [book.authors.join(", "), book.kbName]
        .filter((value) => value.trim().length > 0)
        .join(" · ");
      return [
        {
          id: `catalog:${book.kbId}:${book.documentKey ?? book.bookId}`,
          bookId,
          title,
          detail: detail || null,
        },
      ];
    });
  }
}
