// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useId, useState } from "react";
import { Check, MoreHorizontal } from "lucide-react";
import { useTranslation } from "react-i18next";

import { ConfirmDialog } from "@/components/space/learning/ConfirmDialog";
import {
  deleteKnowledgeBase,
  getKbStudentVisibility,
  reindexKnowledgeBase,
  setKbStudentVisibility,
} from "@/features/knowledge/api/client";

import type { CatalogLibrary, LibraryPermissions } from "./catalog-model";
import { useTmMenu } from "../composer/useTmMenu";

/**
 * A library's maintenance menu. The items follow what the account may do:
 * re-index and delete for its own (or, for an admin, any writable) library,
 * plus the student-visibility switch on a shared one. There is no per-book
 * OCR retry here because no endpoint exists yet.
 */
export function KnowledgeLibraryMenu({
  library,
  permissions,
  onChanged,
  onDeleted,
}: {
  library: CatalogLibrary;
  permissions: LibraryPermissions;
  onChanged: () => void;
  onDeleted: () => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [visible, setVisible] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const menuId = useId();
  const { rootRef, menuRef } = useTmMenu<HTMLDivElement>(open, setOpen, {
    view: visible,
  });

  if (!permissions.canManageLibrary && !permissions.canToggleVisibility) {
    return null;
  }

  const openMenu = () => {
    setError(null);
    setOpen(true);
    if (!permissions.canToggleVisibility) return;
    setVisible(null);
    void getKbStudentVisibility(library.name)
      .then(setVisible)
      .catch(() => {
        setError(t("Couldn't load the knowledge base. Try again."));
      });
  };

  const toggleVisibility = async () => {
    if (busy || visible === null) return;
    setBusy(true);
    setError(null);
    try {
      setVisible(await setKbStudentVisibility(library.name, !visible));
    } catch {
      setError(t("Couldn't load the knowledge base. Try again."));
    } finally {
      setBusy(false);
    }
  };

  const reindex = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await reindexKnowledgeBase(library.kbId);
      setOpen(false);
      onChanged();
    } catch {
      setError(t("Re-index failed"));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await deleteKnowledgeBase(library.kbId);
      setConfirmDelete(false);
      onDeleted();
    } catch {
      setError(t("Delete failed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div ref={rootRef} className="kn-menu-root">
      <button
        type="button"
        className="tm-icon-button"
        aria-label={t("Actions for {{name}}", { name: library.name })}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => (open ? setOpen(false) : openMenu())}
      >
        <MoreHorizontal size={18} strokeWidth={1.8} aria-hidden />
      </button>

      {open ? (
        <div
          ref={menuRef}
          id={menuId}
          role="menu"
          aria-label={t("Library options: {{name}}", { name: library.name })}
          className="kn-menu"
        >
          {permissions.canManageLibrary ? (
            <button
              type="button"
              role="menuitem"
              className="kn-menu-item"
              disabled={busy}
              onClick={() => void reindex()}
            >
              {t("Re-index")}
            </button>
          ) : null}

          {permissions.canToggleVisibility ? (
            <button
              type="button"
              role="menuitemcheckbox"
              aria-checked={visible === true}
              className="kn-menu-item"
              disabled={busy || visible === null}
              onClick={() => void toggleVisibility()}
            >
              <span>{t("Visible to students")}</span>
              {visible ? (
                <Check size={14} strokeWidth={1.8} aria-hidden />
              ) : null}
            </button>
          ) : null}

          {permissions.canDeleteLibrary ? (
            <button
              type="button"
              role="menuitem"
              className="kn-menu-item kn-menu-danger"
              disabled={busy}
              onClick={() => {
                setOpen(false);
                setConfirmDelete(true);
              }}
            >
              {t("Delete knowledge base")}
            </button>
          ) : null}

          {error ? (
            <p className="kn-menu-error" role="alert">
              {error}
            </p>
          ) : null}
        </div>
      ) : null}

      {confirmDelete ? (
        <ConfirmDialog
          title={t("Delete knowledge base")}
          description={t('Delete knowledge base "{{name}}"?', {
            name: library.name,
          })}
          confirmLabel={t("Delete")}
          cancelLabel={t("Cancel")}
          destructive
          busy={busy}
          onConfirm={() => void remove()}
          onClose={() => setConfirmDelete(false)}
          returnFocusRef={rootRef}
        />
      ) : null}
    </div>
  );
}
