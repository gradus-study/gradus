// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useTranslation } from "react-i18next";

import { Button } from "@/shared/ui";

import type {
  CatalogBookRow,
  KnowledgeCatalog,
  LibraryTab,
} from "./catalog-model";
import { panelElementId, tabElementId } from "./KnowledgeTabs";
import { KnowledgeBookRow } from "./KnowledgeBookRow";

/**
 * The catalogue's result area: loading, failure, no libraries, an empty
 * library, an empty filter result, the rows, and "load more". The count is
 * announced once per completed request, not while the query is typed.
 */
export function KnowledgeBookList({
  status,
  catalog,
  rows,
  pendingRows = [],
  activeTab,
  idPrefix,
  hasFilter,
  unavailableLibrary,
  canUploadHere,
  onOpen,
  onReupload,
  onDeleteFailed,
  onOpenReview,
  canReupload,
  canDeleteFailed,
  onLoadMore,
  onRetry,
  onClearFilters,
  onNewLibrary,
  onUpload,
}: {
  status: "idle" | "loading" | "ready" | "failed";
  catalog: KnowledgeCatalog | null;
  rows: readonly CatalogBookRow[];
  /** Just-uploaded queue rows the catalogue has not listed yet. */
  pendingRows?: readonly CatalogBookRow[];
  activeTab: LibraryTab | null;
  idPrefix: string;
  hasFilter: boolean;
  unavailableLibrary: boolean;
  canUploadHere: boolean;
  onOpen: (row: CatalogBookRow, trigger: HTMLElement) => void;
  onReupload?: (row: CatalogBookRow) => void;
  /** Clear a failed upload's queue row. */
  onDeleteFailed?: (row: CatalogBookRow) => Promise<void>;
  /** Absent when the page offers no review entry. */
  onOpenReview?: (row: CatalogBookRow) => void;
  canReupload?: (row: CatalogBookRow) => boolean;
  canDeleteFailed?: (row: CatalogBookRow) => boolean;
  onLoadMore: () => void;
  onRetry: () => void;
  onClearFilters: () => void;
  onNewLibrary: () => void;
  onUpload: () => void;
}) {
  const { t } = useTranslation();
  const panelId = panelElementId(idPrefix, activeTab);
  const labelledBy = activeTab ? tabElementId(idPrefix, activeTab) : undefined;
  const total = Math.max(0, catalog?.total ?? 0);
  const remaining = Math.max(0, total - rows.length);
  const visibleRows = [...pendingRows, ...rows];
  // The books may all be in a library that cannot be opened, so this is not an empty shelf.
  const mayHaveMore =
    total === 0 && !hasFilter && !activeTab?.id &&
    Boolean(catalog?.libraries.some((library) => !library.available));

  return (
    <div
      id={panelId}
      role="tabpanel"
      aria-labelledby={labelledBy}
      className="kn-panel"
    >
      <p className="sr-only" aria-live="polite">
        {status === "ready" && !unavailableLibrary && !mayHaveMore
          ? t("{{count}} books", { count: total })
          : ""}
      </p>

      {status === "loading" || status === "idle" ? (
        <div
          className="tm-skeleton kn-skeleton"
          aria-busy="true"
          aria-label={t("Loading…")}
        >
          {[0, 1, 2, 3, 4, 5].map((index) => (
            <span key={index} />
          ))}
        </div>
      ) : status === "failed" ? (
        <p className="tm-empty-tip" role="alert">
          {t("Couldn't load the knowledge base. Try again.")}{" "}
          <button type="button" className="tm-link-button" onClick={onRetry}>
            {t("Retry")}
          </button>
        </p>
      ) : !catalog || catalog.libraries.length === 0 ? (
        <div className="kn-empty">
          <p className="tm-empty-tip">{t("No knowledge bases available")}</p>
          <Button size="sm" onClick={onNewLibrary}>
            {t("New knowledge base")}
          </Button>
        </div>
      ) : unavailableLibrary ? (
        <p className="tm-empty-tip" role="status">
          {t("This knowledge base is temporarily unavailable. Try again later.")}
        </p>
      ) : mayHaveMore && pendingRows.length === 0 ? (
        <p className="tm-empty-tip" role="status">
          {t("Some knowledge bases are temporarily unavailable. Try again later.")}
        </p>
      ) : total === 0 && pendingRows.length === 0 ? (
        <div className="kn-empty">
          <p className="tm-empty-tip">
            {hasFilter
              ? t("No books match these filters")
              : t("No books in this library yet")}
          </p>
          {hasFilter ? (
            <Button size="sm" variant="secondary" onClick={onClearFilters}>
              {t("Clear filters")}
            </Button>
          ) : canUploadHere ? (
            <Button size="sm" onClick={onUpload}>
              {t("Upload")}
            </Button>
          ) : null}
        </div>
      ) : (
        <>
          <ul className="kn-rows">
            {visibleRows.map((row) => (
              <KnowledgeBookRow
                key={`${row.pendingUpload ? "pending" : "book"}:${row.book.bookId}`}
                row={row}
                onOpen={onOpen}
                onReupload={onReupload}
                onDeleteFailed={onDeleteFailed}
                onOpenReview={onOpenReview}
                canReupload={canReupload}
                canDeleteFailed={canDeleteFailed}
              />
            ))}
          </ul>
          {remaining > 0 ? (
            <div className="kn-more">
              <button
                type="button"
                className="tm-link-button"
                onClick={onLoadMore}
              >
                {t("Load more ({{count}} left)", { count: remaining })}
              </button>
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}
