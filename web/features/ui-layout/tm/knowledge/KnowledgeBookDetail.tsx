// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import Link from "next/link";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type RefObject,
} from "react";
import { ChevronRight, Trash2, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useDisciplineLabel } from "@/hooks/useAcademicMetadata";
import { AcademicMetadataRetry } from "@/components/AcademicMetadataRetry";
import { useDevice } from "@/hooks/useDevice";
import { useModalDialog } from "@/hooks/useModalDialog";
import { Button } from "@/shared/ui";

import type {
  CatalogBook,
  CatalogLibrary,
  LibraryPermissions,
} from "./catalog-model";
import { BookBibliography, CatalogBookRow } from "./catalog-model";
import { OcrBadgeView, QueueStatusChip } from "./KnowledgeBookRow";
import type { CatalogQueueStatus, OcrQueueState } from "./ocr-queue-types";

/**
 * One book's details and the action allowed on it. The heading keeps the
 * title and the author; "Read" is the panel's one primary action, and the
 * bibliographic block (subject first) stays collapsed until asked for. A
 * desktop keeps the panel beside the list; a phone opens the same content as
 * a bottom sheet with a focus trap. `LibraryPermissions` decides whether the
 * book has anything to open or delete, so this page never shows a dead link
 * or an action the account cannot take.
 */
export function KnowledgeBookDetail({
  book,
  library,
  permissions,
  queue,
  queueState,
  readerHref,
  returnFocusRef,
  onClose,
  onDeleted,
  onDeleteFailed,
  onReupload,
  onOpenReview,
}: {
  book: CatalogBook;
  library: CatalogLibrary;
  permissions: LibraryPermissions;
  queue?: CatalogQueueStatus | null;
  /**
   * The newest queue row's state even when that row has no chip of its own.
   * An ingested row settles a stale catalogue failure.
   */
  queueState?: OcrQueueState | null;
  readerHref?: string;
  returnFocusRef: RefObject<HTMLElement | null>;
  onClose: () => void;
  onDeleted: () => Promise<void>;
  /** Clear a failed upload through its OCR queue row. */
  onDeleteFailed?: () => Promise<void>;
  onReupload?: () => void;
  /** Absent when the page offers no review entry. */
  onOpenReview?: () => void;
}) {
  const { isDesktop } = useDevice();

  if (isDesktop) {
    return (
      <DesktopDetail
        book={book}
        library={library}
        permissions={permissions}
        queue={queue}
        queueState={queueState}
        readerHref={readerHref}
        returnFocusRef={returnFocusRef}
        onClose={onClose}
        onDeleted={onDeleted}
        onDeleteFailed={onDeleteFailed}
        onReupload={onReupload}
        onOpenReview={onOpenReview}
      />
    );
  }
  return (
    <MobileDetail
      book={book}
      library={library}
      permissions={permissions}
      queue={queue}
      queueState={queueState}
      readerHref={readerHref}
      returnFocusRef={returnFocusRef}
      onClose={onClose}
      onDeleted={onDeleted}
      onDeleteFailed={onDeleteFailed}
      onReupload={onReupload}
      onOpenReview={onOpenReview}
    />
  );
}

function DesktopDetail(props: DetailProps) {
  const { book, onClose, returnFocusRef } = props;
  const titleId = useId();
  const panelRef = useRef<HTMLElement>(null);

  useEffect(() => {
    panelRef.current?.focus();
  }, [book.bookId]);

  useEffect(
    () => () => {
      if (returnFocusRef.current?.isConnected) returnFocusRef.current.focus();
    },
    [returnFocusRef],
  );

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      onClose();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  return (
    <aside
      ref={panelRef}
      role="complementary"
      aria-labelledby={titleId}
      tabIndex={-1}
      className="kn-detail"
    >
      <DetailBody key={book.bookId} {...props} titleId={titleId} />
    </aside>
  );
}

function MobileDetail(props: DetailProps) {
  const { book, onClose, returnFocusRef } = props;
  const titleId = useId();
  const dialogRef = useModalDialog(onClose, false, returnFocusRef);

  return (
    <div
      className="kn-sheet-overlay"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className="kn-sheet"
      >
        <DetailBody key={book.bookId} {...props} titleId={titleId} />
      </div>
    </div>
  );
}

interface DetailProps {
  book: CatalogBook;
  library: CatalogLibrary;
  permissions: LibraryPermissions;
  queue?: CatalogQueueStatus | null;
  queueState?: OcrQueueState | null;
  readerHref?: string;
  returnFocusRef: RefObject<HTMLElement | null>;
  onClose: () => void;
  onDeleted: () => Promise<void>;
  onDeleteFailed?: () => Promise<void>;
  onReupload?: () => void;
  /** Absent when the page offers no review entry. */
  onOpenReview?: () => void;
}

function DetailBody({
  book,
  library,
  permissions,
  queue,
  queueState,
  readerHref,
  onClose,
  onDeleted,
  onDeleteFailed,
  onReupload,
  onOpenReview,
  titleId,
}: DetailProps & { titleId: string }) {
  const { t } = useTranslation();
  const disciplineLabel = useDisciplineLabel();
  const [confirmKind, setConfirmKind] = useState<"book" | "failed" | null>(
    null,
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const confirmCancelRef = useRef<HTMLButtonElement>(null);
  // The delete button is unmounted while the confirmation replaces the action
  // row, so focus is restored when it comes back rather than before.
  const focusDeleteOnReturn = useRef<"book" | "failed" | null>(null);
  // A row the catalogue keeps out of the list adds no status here either, so
  // the panel never renders an empty status container.
  const view = new CatalogBookRow(book, {
    allTab: false,
    etAlLabel: t("et al."),
    queue: queue && !queue.hidden ? queue : null,
    queueState,
  });
  const queueStatus = view.queueStatus;
  // Only show the status row when it has something to say: a chip, the hint
  // under a queued row, or the explanation for an abnormal recognition state.
  // A partial book whose gaps the queue lists shows the merged chip alone.
  const mergesGapReview = view.mergesGapReview;
  const badge = mergesGapReview ? null : view.status;
  const queueChip =
    queueStatus !== null &&
    (queueStatus.state === "ingested"
      ? queueStatus.gapReview
      : queueStatus.labelKey !== null);
  // The queue row is the newer word on the book: the status that draws the
  // chip also supplies the hint and the explanation. Only a row with nothing
  // to say falls back to the catalogue's own recognition state.
  const statusHintKey = queueStatus?.hintKey ?? null;
  const statusExplanationKey =
    queueStatus?.explanationKey ??
    (view.queueCoversRecognition ? null : view.recognition.explanationKey);
  const showStatus =
    badge !== null ||
    queueChip ||
    statusHintKey !== null ||
    statusExplanationKey !== null;
  const bibliography = new BookBibliography(
    book,
    library.name,
    view.subject ? disciplineLabel(view.subject) : "",
  );
  const canRead = Boolean(readerHref) && permissions.canReadBook(book);
  const canReupload = Boolean(onReupload) && queueStatus?.failed === true;
  const canDeleteFailed =
    Boolean(onDeleteFailed) && queueStatus?.failed === true;
  // A failed queue row is deleted through the queue route, which also clears
  // the raw file and index entries; offering the book route beside it would
  // leave the queue row behind.
  const canDelete = !canDeleteFailed && permissions.canDeleteBook(book);
  const confirming = confirmKind !== null;

  // A keyboard user who chose "delete" lands on the safe answer, so Enter
  // never removes the book by accident.
  useEffect(() => {
    if (confirming) confirmCancelRef.current?.focus();
  }, [confirming]);

  const cancelConfirm = () => {
    focusDeleteOnReturn.current = confirmKind;
    setConfirmKind(null);
  };

  // Escape backs out of the confirmation wherever focus sits, and must not
  // also close the panel or the phone sheet.
  useEffect(() => {
    if (!confirmKind) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      if (busy) return;
      focusDeleteOnReturn.current = confirmKind;
      setConfirmKind(null);
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [confirmKind, busy]);

  const attachDelete =
    (kind: "book" | "failed") => (node: HTMLButtonElement | null) => {
      if (!node || focusDeleteOnReturn.current !== kind) return;
      focusDeleteOnReturn.current = null;
      node.focus();
    };

  const remove = async () => {
    if (busy || !confirmKind) return;
    setBusy(true);
    setError(null);
    try {
      if (confirmKind === "failed") {
        await onDeleteFailed?.();
      } else {
        await onDeleted();
      }
      onClose();
    } catch {
      setError(t("Delete failed"));
      setBusy(false);
    }
  };

  return (
    <>
      <header className="kn-detail-head">
        <div className="kn-detail-heading">
          <h2 id={titleId} className="kn-detail-title">
            {view.title}
          </h2>
          {view.authorsLabel ? (
            <p className="kn-detail-author">{view.authorsLabel}</p>
          ) : null}
        </div>
        <button
          type="button"
          className="tm-icon-button"
          aria-label={t("Close")}
          onClick={onClose}
        >
          <X size={16} strokeWidth={1.8} aria-hidden />
        </button>
      </header>
      <AcademicMetadataRetry />

      {showStatus ? (
        <div className="kn-detail-status">
          {badge ? <OcrBadgeView badge={badge} /> : null}
          {view.queueStatus ? (
            <QueueStatusChip
              status={view.queueStatus}
              partialGapPages={
                mergesGapReview ? view.gapPageCount : undefined
              }
              onOpenReview={onOpenReview}
            />
          ) : null}
          {statusHintKey ? (
            <span className="kn-detail-status-note">
              {t(statusHintKey)}
            </span>
          ) : statusExplanationKey ? (
            <span className="kn-detail-status-note">
              {t(statusExplanationKey)}
            </span>
          ) : null}
        </div>
      ) : null}

      {view.queueStatus?.error ? (
        <p className="kn-detail-queue-error" title={view.queueStatus.error}>
          {view.queueStatus.error}
        </p>
      ) : null}

      {confirming ? (
        <div className="kn-detail-confirm">
          <p>
            {confirmKind === "failed"
              ? t('Delete "{{title}}" from the OCR queue?', {
                  title: view.title,
                })
              : t('Delete this book from "{{library}}"?', {
                  library: library.name,
                })}
          </p>
          <div className="kn-detail-actions">
            <Button
              ref={confirmCancelRef}
              size="sm"
              variant="ghost"
              disabled={busy}
              onClick={cancelConfirm}
            >
              {t("Cancel")}
            </Button>
            <Button
              size="sm"
              variant="danger"
              loading={busy}
              onClick={() => void remove()}
            >
              {t("Delete")}
            </Button>
          </div>
        </div>
      ) : canRead || canDelete || canReupload || canDeleteFailed ? (
        <div className="kn-detail-action-row">
          {canReupload ? (
            <Button size="sm" variant="secondary" onClick={onReupload}>
              {t("Re-upload")}
            </Button>
          ) : null}
          {canDeleteFailed ? (
            <button
              ref={attachDelete("failed")}
              type="button"
              className="kn-detail-delete"
              aria-label={t("Delete this failed upload")}
              onClick={() => {
                setError(null);
                setConfirmKind("failed");
              }}
            >
              <Trash2 size={14} strokeWidth={1.8} aria-hidden />
              {t("Delete")}
            </button>
          ) : null}
          {canRead && readerHref ? (
            <Link className="kn-detail-read" href={readerHref}>
              {t("Read")}
            </Link>
          ) : null}
          {canDelete ? (
            <button
              ref={attachDelete("book")}
              type="button"
              className="kn-detail-delete"
              aria-label={t("Delete this book")}
              onClick={() => {
                setError(null);
                setConfirmKind("book");
              }}
            >
              <Trash2 size={14} strokeWidth={1.8} aria-hidden />
              {t("Delete")}
            </button>
          ) : null}
        </div>
      ) : null}

      {error ? (
        <p className="kn-detail-error" role="alert">
          {error}
        </p>
      ) : null}

      {bibliography.fields.length || bibliography.markers.length ? (
        <details className="kn-detail-bib">
          <summary>
            <ChevronRight
              size={14}
              strokeWidth={1.8}
              aria-hidden
              className="kn-detail-bib-caret"
            />
            {t("Book information")}
          </summary>
          {bibliography.markers.length ? (
            <p className="kn-detail-markers">
              {bibliography.markers.map((key) => (
                <span key={key} className="kn-detail-marker">
                  {t(key)}
                </span>
              ))}
            </p>
          ) : null}
          <dl className="kn-detail-list">
            {bibliography.fields.map((field) => (
              <div className="kn-detail-row" key={field.labelKey}>
                <dt>{t(field.labelKey)}</dt>
                <dd>{field.value}</dd>
              </div>
            ))}
          </dl>
        </details>
      ) : null}

    </>
  );
}
