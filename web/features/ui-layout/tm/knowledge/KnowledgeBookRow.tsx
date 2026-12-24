// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { useDisciplineLabel } from "@/hooks/useAcademicMetadata";
import { AcademicMetadataRetry } from "@/components/AcademicMetadataRetry";
import { Button } from "@/shared/ui";

import type { CatalogBookRow, OcrBadge } from "./catalog-model";
import type { CatalogQueueStatus } from "./ocr-queue-types";

/** The one status presentation: text always, colour only as a second cue. */
export function OcrBadgeView({ badge }: { badge: OcrBadge }) {
  const { t } = useTranslation();
  const label =
    badge.labelCount !== undefined
      ? t(badge.labelKey, { count: badge.labelCount })
      : t(badge.labelKey);
  if (badge.tone === "muted") {
    return <span className="kn-status kn-status-muted">{label}</span>;
  }
  return (
    <span className="kn-status" data-tone={badge.tone}>
      {label}
    </span>
  );
}

/**
 * The incremental-queue chip. A queued or running row speaks; an ingested row
 * with gaps turns its chip into the review entry (block 2 will connect it);
 * an ingested row without gaps says nothing at all.
 */
export function QueueStatusChip({
  status,
  onOpenReview,
  partialGapPages,
}: {
  status: CatalogQueueStatus;
  onOpenReview?: () => void;
  /**
   * The book's gap count when the book itself is partial. The chip then
   * speaks for the book's badge too, so the two labels become one.
   */
  partialGapPages?: number;
}) {
  const { t } = useTranslation();
  if (status.hidden) return null;
  if (status.state === "ingested") {
    if (!status.gapReview) return null;
    // The server may know the book has gaps without listing the pages; the
    // entry stays, and an unknown count is left out rather than invented.
    const count = Math.max(status.gapPages, partialGapPages ?? 0);
    const label =
      partialGapPages !== undefined
        ? count > 0
          ? t("{{count}} pages not recognised", { count })
          : t("Some pages not recognised")
        : count > 0
          ? t("{{count}} pages to review", { count })
          : t("Pages to review");
    if (!onOpenReview) {
      return (
        <span className="kn-status" data-tone="warning">
          {label}
        </span>
      );
    }
    return (
      <button
        type="button"
        className="kn-status kn-status-action"
        data-tone="warning"
        onClick={onOpenReview}
      >
        {label}
      </button>
    );
  }
  if (!status.labelKey) return null;
  return (
    <span className="kn-status" data-tone={status.tone}>
      {t(status.labelKey)}
    </span>
  );
}

/**
 * One book in the catalogue: the title, then the author and subject (plus the
 * library in the all-libraries view). A book that is usable normally shows no
 * status; only an abnormal recognition state does, in words as well as colour.
 */
export function KnowledgeBookRow({
  row,
  onOpen,
  onReupload,
  onDeleteFailed,
  onOpenReview,
  canReupload,
  canDeleteFailed,
}: {
  row: CatalogBookRow;
  onOpen: (row: CatalogBookRow, trigger: HTMLElement) => void;
  onReupload?: (row: CatalogBookRow) => void;
  /** Clear a failed upload's queue row. */
  onDeleteFailed?: (row: CatalogBookRow) => Promise<void>;
  /** Absent when the page offers no review entry. */
  onOpenReview?: (row: CatalogBookRow) => void;
  canReupload?: (row: CatalogBookRow) => boolean;
  canDeleteFailed?: (row: CatalogBookRow) => boolean;
}) {
  const { t } = useTranslation();
  const descriptionId = useId();
  const disciplineLabel = useDisciplineLabel();
  const mainRef = useRef<HTMLButtonElement>(null);
  const confirmCancelRef = useRef<HTMLButtonElement>(null);
  const deleteTriggerRef = useRef<HTMLButtonElement>(null);
  const focusDeleteOnReturn = useRef(false);
  // The confirmation replaces the row's actions, so focus lands on the safe
  // answer once it appears (the same rule as the detail's delete confirm).
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState(false);
  const meta = [
    row.authorsLabel,
    row.subject ? disciplineLabel(row.subject) : null,
    row.kbName,
  ].filter((part): part is string => Boolean(part));
  const queue = row.queueStatus;
  const mergesGapReview = row.mergesGapReview;
  // The gap entry and the partial badge merge into the review chip; every
  // other queue row keeps its own label.
  const queueLabel = queue
    ? queue.state === "ingested" && queue.gapReview
      ? mergesGapReview
        ? row.gapPageCount > 0
          ? t("{{count}} pages not recognised", { count: row.gapPageCount })
          : t("Some pages not recognised")
        : queue.gapPages > 0
          ? t("{{count}} pages to review", { count: queue.gapPages })
          : t("Pages to review")
      : queue.labelKey
        ? t(queue.labelKey)
        : null
    : null;
  // A hint only exists when its translated text does; an empty resource must
  // not leave a blank line under the title.
  const hint = queue?.hintKey ? t(queue.hintKey).trim() : "";
  // The book's own status and the queue status are both part of the row, so
  // both are part of what a screen reader hears.
  const statusLabel = [
    queueLabel,
    row.status && !mergesGapReview
      ? row.status.labelCount !== undefined
        ? t(row.status.labelKey, { count: row.status.labelCount })
        : t(row.status.labelKey)
      : null,
  ]
    .filter((part): part is string => Boolean(part))
    .join(", ");
  const label = [row.title, ...meta, statusLabel]
    .filter((part): part is string => Boolean(part))
    .join(", ");
  const canReuploadNow =
    queue?.failed === true &&
    Boolean(onReupload) &&
    (!canReupload || canReupload(row));
  const canDeleteNow =
    queue?.failed === true &&
    Boolean(onDeleteFailed) &&
    (!canDeleteFailed || canDeleteFailed(row));
  const gapReview = queue?.state === "ingested" && queue.gapReview;
  const hintId = `${descriptionId}-hint`;
  const errorId = `${descriptionId}-error`;
  // The short label names the row; the hint and admin error are
  // descriptions, so screen readers still hear them without repeating them
  // in the button's name.
  const describedByIds = [
    hint ? hintId : null,
    queue?.error ? errorId : null,
  ].filter((id): id is string => id !== null);
  const inlineBadge = row.status && !mergesGapReview ? row.status : null;
  const inlineQueue = queue && !gapReview && queue.labelKey ? queue : null;
  const inlineChip =
    inlineBadge || inlineQueue ? (
      <>
        {inlineBadge ? <OcrBadgeView badge={inlineBadge} /> : null}
        {inlineQueue ? <QueueStatusChip status={inlineQueue} /> : null}
      </>
    ) : null;
  const sideChip =
    gapReview && queue ? (
      <QueueStatusChip
        status={queue}
        partialGapPages={mergesGapReview ? row.gapPageCount : undefined}
        onOpenReview={onOpenReview ? () => onOpenReview(row) : undefined}
      />
    ) : null;
  const sideAction = (
    <>
      {canReuploadNow && onReupload ? (
        <button
          type="button"
          className="kn-row-action"
          onClick={() => onReupload(row)}
        >
          {t("Re-upload")}
        </button>
      ) : null}
      {canDeleteNow ? (
        <button
          ref={deleteTriggerRef}
          type="button"
          className="kn-row-action kn-row-action-danger"
          aria-label={t("Delete this failed upload")}
          onClick={() => {
            setDeleteError(false);
            setConfirming(true);
          }}
        >
          {t("Delete")}
        </button>
      ) : null}
    </>
  );

  // A confirmation replaces the actions; the safe answer takes focus so a
  // stray Enter cannot clear the row.
  useEffect(() => {
    if (confirming) confirmCancelRef.current?.focus();
  }, [confirming]);

  const cancelConfirm = () => {
    focusDeleteOnReturn.current = true;
    setConfirming(false);
  };

  // Escape backs out of the row confirmation wherever focus sits, matching
  // the detail panel's confirm.
  useEffect(() => {
    if (!confirming) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      if (deleting) return;
      focusDeleteOnReturn.current = true;
      setConfirming(false);
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [confirming, deleting]);

  // The trigger is unmounted while the confirmation replaces it; focus comes
  // back when it mounts again.
  useEffect(() => {
    if (!confirming && focusDeleteOnReturn.current) {
      focusDeleteOnReturn.current = false;
      deleteTriggerRef.current?.focus();
    }
  }, [confirming]);

  const confirmDelete = () => {
    if (!onDeleteFailed || deleting) return;
    setDeleting(true);
    setDeleteError(false);
    void onDeleteFailed(row)
      .then(() => setConfirming(false))
      .catch(() => setDeleteError(true))
      .finally(() => setDeleting(false));
  };

  const confirmDialog = confirming ? (
    <div className="kn-row-confirm" role="group">
      <p>{t('Delete "{{title}}" from the OCR queue?', { title: row.title })}</p>
      <div className="kn-row-confirm-actions">
        <Button
          ref={confirmCancelRef}
          size="sm"
          variant="ghost"
          disabled={deleting}
          onClick={cancelConfirm}
        >
          {t("Cancel")}
        </Button>
        <Button
          size="sm"
          variant="danger"
          loading={deleting}
          onClick={confirmDelete}
        >
          {t("Delete")}
        </Button>
      </div>
      {deleteError ? (
        <p className="kn-row-confirm-error" role="alert">
          {t("Delete failed")}
        </p>
      ) : null}
    </div>
  ) : null;

  const content = (
    <>
      <span className="kn-row-head">
        <span className="kn-row-title">{row.title}</span>
        {inlineChip}
      </span>
      {meta.length ? (
        <span className="kn-row-meta">{meta.join(" · ")}</span>
      ) : null}
      {hint ? (
        <span id={hintId} className="kn-row-hint">
          {hint}
        </span>
      ) : null}
      {queue?.error ? (
        <span id={errorId} className="kn-row-error" title={queue.error}>
          {queue.error}
        </span>
      ) : null}
    </>
  );

  return (
    <li className="kn-row-item">
      <div
        className={row.pendingUpload ? "kn-row" : "kn-row kn-row-clickable"}
        onClick={
          row.pendingUpload
            ? undefined
            : (event) => {
                if (
                  event.target instanceof Element &&
                  event.target.closest("button, a, .kn-row-confirm")
                ) {
                  return;
                }
                onOpen(row, mainRef.current ?? event.currentTarget);
              }
        }
      >
        {row.pendingUpload ? (
          <div className="kn-row-main">{content}</div>
        ) : (
          <button
            ref={mainRef}
            type="button"
            className="kn-row-main"
            aria-label={label}
            aria-describedby={
              describedByIds.length ? describedByIds.join(" ") : undefined
            }
            onClick={(event) => onOpen(row, event.currentTarget)}
          >
            {content}
          </button>
        )}
        <AcademicMetadataRetry />
        {confirmDialog || sideChip || canReuploadNow || canDeleteNow ? (
          <div className="kn-row-side">
            {confirmDialog ?? (
              <>
                {sideChip}
                {sideAction}
              </>
            )}
          </div>
        ) : null}
      </div>
    </li>
  );
}
