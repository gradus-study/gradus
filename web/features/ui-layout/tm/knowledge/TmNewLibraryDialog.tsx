// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useId, useState, type RefObject } from "react";
import { X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { createKnowledgeBase } from "@/features/knowledge/api/client";
import { useModalDialog } from "@/hooks/useModalDialog";
import { Button } from "@/shared/ui";

/**
 * Create one book library. Only the name is asked for: the library engine is
 * always library_search, so there is nothing here a learner should choose.
 */
export function TmNewLibraryDialog({
  initialName,
  returnFocusRef,
  onClose,
  onCreated,
}: {
  initialName: string;
  returnFocusRef: RefObject<HTMLElement | null>;
  onClose: () => void;
  onCreated: (created: { id: string | null; name: string }) => void | Promise<void>;
}) {
  const { t } = useTranslation();
  const titleId = useId();
  const [name, setName] = useState(initialName);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dialogRef = useModalDialog(onClose, busy, returnFocusRef);
  const trimmed = name.trim();

  const submit = async () => {
    if (busy || !trimmed) return;
    setBusy(true);
    setError(null);
    try {
      const result = await createKnowledgeBase({
        name: trimmed,
        provider: "library_search",
        files: [],
      });
      await onCreated({ id: result.id ?? null, name: trimmed });
    } catch {
      setError(t("Create failed"));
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
            {t("New knowledge base")}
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

        <form
          className="tm-dialog-body"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <label className="tm-field">
            <span className="tm-field-label">{t("Name")}</span>
            <input
              className="tm-input"
              value={name}
              required
              maxLength={80}
              disabled={busy}
              data-modal-initial-focus
              onChange={(event) => setName(event.target.value)}
            />
          </label>

          {error ? (
            <p className="tm-dialog-error" role="alert">
              {error}
            </p>
          ) : null}

          <div className="tm-dialog-foot kn-dialog-foot">
            <Button variant="ghost" disabled={busy} onClick={onClose}>
              {t("Cancel")}
            </Button>
            <Button type="submit" loading={busy} disabled={!trimmed}>
              {t("Create")}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
