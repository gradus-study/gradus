// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useId, useState, type RefObject } from "react";
import { X } from "lucide-react";
import { useTranslation } from "react-i18next";

import FileDropZone from "@/components/knowledge/FileDropZone";
import { getKnowledgeUploadPolicy, uploadKnowledgeBaseFiles } from "@/features/knowledge/api/client";
import { useModalDialog } from "@/hooks/useModalDialog";
import {
  DEFAULT_UPLOAD_POLICY,
  validateFiles,
} from "@/lib/knowledge-helpers";
import { notify } from "@/lib/notifications";
import { Button } from "@/shared/ui";

import type { CatalogLibrary } from "./catalog-model";

/**
 * Upload into one writable library. The existing drop zone owns file
 * selection and validation; this dialog only says where the files go, then
 * hands the successful batch and its target library back so the page can
 * refresh silently.
 */
export function TmUploadDialog({
  libraries,
  defaultLibraryId,
  returnFocusRef,
  onClose,
  onUploaded,
}: {
  libraries: readonly CatalogLibrary[];
  defaultLibraryId: string | null;
  returnFocusRef: RefObject<HTMLElement | null>;
  onClose: () => void;
  onUploaded: (count: number, libraryId: string) => void | Promise<void>;
}) {
  const { t } = useTranslation();
  const titleId = useId();
  const [policy, setPolicy] = useState(DEFAULT_UPLOAD_POLICY);
  const [files, setFiles] = useState<File[]>([]);
  const [targetId, setTargetId] = useState(
    defaultLibraryId ?? libraries[0]?.kbId ?? "",
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dialogRef = useModalDialog(onClose, busy, returnFocusRef);
  const selection = validateFiles(files, policy, t);
  const target = libraries.find((library) => library.kbId === targetId) ?? null;

  useEffect(() => {
    let cancelled = false;
    void getKnowledgeUploadPolicy()
      .then((value) => {
        if (!cancelled) setPolicy(value);
      })
      .catch(() => {
        // The server still validates the batch; the default policy keeps the
        // picker usable when the hint request fails.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const submit = async () => {
    if (busy || !target || selection.validFiles.length === 0) return;
    setBusy(true);
    setError(null);
    try {
      const result = await uploadKnowledgeBaseFiles(
        target.kbId,
        selection.validFiles,
      );
      const skipped = result.skipped_files ?? [];
      if (skipped.length === 1) {
        const title = skipped[0].title || skipped[0].filename;
        notify(
          t("“{{title}}” is already in this library; not uploaded again", {
            title,
          }),
        );
      } else if (skipped.length > 1) {
        const titles = skipped
          .map((item) => item.title || item.filename)
          .join(" · ");
        notify(
          t(
            "These files are already in this library; not uploaded again: {{titles}}",
            { titles },
          ),
        );
      }
      // The all-PDF response lists each queued file in both `files` and
      // `ocr_queue`; mixed batches use `files` for immediate uploads and
      // `ocr_queue` for PDFs. Count the union so a PDF is never counted twice.
      const acceptedNames = new Set<string>([
        ...(result.files ?? []),
        ...(result.ocr_queue ?? []).flatMap((row) =>
          row.name ? [row.name] : [],
        ),
      ]);
      const accepted =
        Array.isArray(result.files) || Array.isArray(result.ocr_queue)
          ? acceptedNames.size
          : selection.validFiles.length - skipped.length;
      await onUploaded(accepted, target.kbId);
    } catch {
      setError(t("Upload failed"));
      setBusy(false);
    }
  };

  return (
    <div
      className="tm-dialog-overlay"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className="tm-dialog"
      >
        <header className="tm-dialog-head">
          <h2 id={titleId} className="tm-dialog-title">
            {t("Upload")}
          </h2>
          <button
            type="button"
            className="tm-icon-button"
            aria-label={t("Close")}
            disabled={busy}
            onClick={onClose}
          >
            <X size={16} strokeWidth={1.8} aria-hidden />
          </button>
        </header>

        <div className="tm-dialog-body">
          <label className="tm-field">
            <span className="tm-field-label">{t("Upload to")}</span>
            <select
              className="tm-input"
              value={targetId}
              disabled={busy}
              data-modal-initial-focus
              onChange={(event) => setTargetId(event.target.value)}
            >
              {libraries.map((library) => (
                <option key={library.kbId} value={library.kbId}>
                  {library.name}
                </option>
              ))}
            </select>
          </label>

          <FileDropZone
            files={files}
            onChange={setFiles}
            uploadPolicy={policy}
            disabled={busy}
          />

          {error ? (
            <p className="tm-dialog-error" role="alert">
              {error}
            </p>
          ) : null}
        </div>

        <footer className="tm-dialog-foot">
          <Button variant="ghost" disabled={busy} onClick={onClose}>
            {t("Cancel")}
          </Button>
          <Button
            loading={busy}
            disabled={!target || selection.validFiles.length === 0}
            onClick={() => void submit()}
          >
            {t("Upload")}
          </Button>
        </footer>
      </div>
    </div>
  );
}
