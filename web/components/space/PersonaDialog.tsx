"use client";

/**
 * MIT-licensed project file (not derived from DeepTutor sources).
 *
 * The persona dialog: one large dialog for reading, creating and
 * editing a persona. Fields are the name, a one-line summary and the persona
 * body itself; the body grows with its content instead of scrolling inside a
 * fixed box. Wide on desktop, full-screen sheet at phone width.
 *
 * The name is free text in any language — the id is the server's business and
 * never appears here.
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
  type ReactNode,
  type RefObject,
} from "react";
import dynamic from "next/dynamic";
import { useTranslation } from "react-i18next";
import { Loader2, X } from "lucide-react";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { useModalDialog } from "@/hooks/useModalDialog";
import { Button } from "@/shared/ui/Button";

// Lazy-load the markdown renderer so the heavier markdown deps only ship when
// someone actually opens a persona.
const PersonaMarkdown = dynamic(
  () => import("@/components/common/SimpleMarkdownRenderer"),
  { ssr: false },
);

export interface PersonaDraft {
  name: string;
  description: string;
  content: string;
}

/** Taller than any playbook initial view, then grows with the text. */
const MIN_TEXTAREA_HEIGHT = 240;

/** Drop the YAML frontmatter block so the reader shows just the playbook. */
export function stripPersonaFrontmatter(md: string): string {
  const match = md.match(/^---\s*\n[\s\S]*?\n---\s*\n?/);
  return match ? md.slice(match[0].length) : md;
}

function Sheet({
  labelledBy,
  onRequestClose,
  closeDisabled,
  returnFocusRef,
  busy,
  title,
  children,
  footer,
}: {
  labelledBy: string;
  onRequestClose: () => void;
  closeDisabled?: boolean;
  returnFocusRef?: RefObject<HTMLElement | null>;
  busy?: boolean;
  title: ReactNode;
  children: ReactNode;
  footer: ReactNode;
}) {
  const { t } = useTranslation();
  const dialogRef = useModalDialog(onRequestClose, closeDisabled, returnFocusRef);
  const handleBackdrop = (event: MouseEvent<HTMLDivElement>) => {
    if (event.target === event.currentTarget && !closeDisabled) onRequestClose();
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-stretch justify-center bg-[var(--overlay)] sm:items-center sm:p-6"
      onMouseDown={handleBackdrop}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={labelledBy}
        aria-busy={busy || undefined}
        tabIndex={-1}
        className="flex h-[100dvh] w-full flex-col overflow-hidden border-[var(--border)] bg-[var(--card)] text-[var(--foreground)] outline-hidden sm:h-auto sm:max-h-[90dvh] sm:max-w-[680px] sm:rounded-2xl sm:border sm:shadow-2xl"
      >
        <header className="flex shrink-0 items-start justify-between gap-4 border-b border-[var(--border)] px-5 py-4 sm:px-6">
          <h2
            id={labelledBy}
            className="min-w-0 break-words pt-1 text-[17px] font-semibold leading-6 tracking-tight"
          >
            {title}
          </h2>
          <button
            type="button"
            onClick={onRequestClose}
            disabled={busy || closeDisabled}
            aria-label={t("Close")}
            className="-mr-2 flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)] disabled:opacity-40 sm:h-9 sm:w-9"
          >
            <X className="h-4 w-4" />
          </button>
        </header>
        {children}
        <footer className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-[var(--border)] px-5 py-3 sm:px-6">
          {footer}
        </footer>
      </div>
    </div>
  );
}

export function PersonaEditorDialog({
  mode,
  initial,
  saving,
  error,
  onSave,
  onClose,
  returnFocusRef,
}: {
  mode: "create" | "edit";
  initial: PersonaDraft;
  saving: boolean;
  error: string | null;
  onSave: (draft: PersonaDraft) => void;
  onClose: () => void;
  returnFocusRef?: RefObject<HTMLElement | null>;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<PersonaDraft>(initial);
  const [nameError, setNameError] = useState<string | null>(null);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const dirty = useMemo(
    () => JSON.stringify(draft) !== JSON.stringify(initial),
    [draft, initial],
  );

  // Grow with the content: start generous, never cut the text off.
  useEffect(() => {
    const element = textareaRef.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${Math.max(MIN_TEXTAREA_HEIGHT, element.scrollHeight)}px`;
  }, [draft.content]);

  const requestClose = useCallback(() => {
    if (saving) return;
    if (dirty) {
      setConfirmDiscard(true);
      return;
    }
    onClose();
  }, [dirty, onClose, saving]);

  const submit = () => {
    if (saving) return;
    if (!draft.name.trim()) {
      setNameError(t("Give the persona a name first."));
      return;
    }
    setNameError(null);
    onSave({
      name: draft.name.trim(),
      description: draft.description.trim(),
      content: draft.content,
    });
  };

  return (
    <>
      <Sheet
        labelledBy="persona-dialog-title"
        onRequestClose={requestClose}
        closeDisabled={saving}
        returnFocusRef={returnFocusRef}
        busy={saving}
        title={mode === "create" ? t("New persona") : t("Edit persona")}
        footer={
          <>
            <Button
              variant="ghost"
              className="min-h-11 px-4"
              onClick={requestClose}
              disabled={saving}
            >
              {t("Cancel")}
            </Button>
            <Button
              className="min-h-11 px-5"
              onClick={submit}
              loading={saving}
            >
              {t("Save")}
            </Button>
          </>
        }
      >
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4 sm:px-6">
          <div className="grid gap-4">
            <label className="grid gap-1.5 text-[13px] font-medium text-[var(--foreground)]">
              {t("Name")}
              <input
                value={draft.name}
                onChange={(event) => {
                  setDraft({ ...draft, name: event.target.value });
                  setNameError(null);
                }}
                maxLength={20}
                autoComplete="off"
                data-modal-initial-focus
                aria-invalid={nameError ? true : undefined}
                aria-describedby={nameError ? "persona-dialog-name-error" : undefined}
                placeholder={t("personas.name.placeholder")}
                className={`min-h-11 w-full rounded-xl border bg-[var(--background)] px-3 text-[15px] font-normal text-[var(--foreground)] outline-hidden transition-colors placeholder:text-[var(--muted-foreground)] focus-visible:border-[var(--ring)] ${
                  nameError ? "border-[var(--destructive)]" : "border-[var(--border)]"
                }`}
              />
            </label>
            {nameError ? (
              <p
                id="persona-dialog-name-error"
                role="alert"
                className="-mt-2 text-[12.5px] text-[var(--destructive)]"
              >
                {nameError}
              </p>
            ) : null}

            <label className="grid gap-1.5 text-[13px] font-medium text-[var(--foreground)]">
              {t("Description")}
              <input
                value={draft.description}
                onChange={(event) =>
                  setDraft({ ...draft, description: event.target.value })
                }
                maxLength={40}
                autoComplete="off"
                placeholder={t("personas.description.placeholder")}
                className="min-h-11 w-full rounded-xl border border-[var(--border)] bg-[var(--background)] px-3 text-[15px] font-normal text-[var(--foreground)] outline-hidden transition-colors placeholder:text-[var(--muted-foreground)] focus-visible:border-[var(--ring)]"
              />
            </label>

            <div className="grid gap-1.5">
              <label
                htmlFor="persona-dialog-body"
                className="text-[13px] font-medium text-[var(--foreground)]"
              >
                {t("Persona")}
              </label>
              <textarea
                id="persona-dialog-body"
                ref={textareaRef}
                value={draft.content}
                onChange={(event) =>
                  setDraft({ ...draft, content: event.target.value })
                }
                spellCheck={false}
                placeholder={t("personas.body.placeholder")}
                className="w-full resize-none overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--background)] px-3 py-2.5 text-[15px] leading-[1.75] text-[var(--foreground)] outline-hidden transition-colors placeholder:text-[var(--muted-foreground)] focus-visible:border-[var(--ring)]"
              />
            </div>

            {error ? (
              <p role="alert" className="text-[12.5px] text-[var(--destructive)]">
                {error}
              </p>
            ) : null}
          </div>
        </div>
      </Sheet>

      <ConfirmDialog
        open={confirmDiscard}
        title={t("Discard changes?")}
        confirmLabel={t("Discard")}
        cancelLabel={t("Keep editing")}
        tone="danger"
        onConfirm={() => {
          setConfirmDiscard(false);
          onClose();
        }}
        onCancel={() => setConfirmDiscard(false)}
      >
        {t("Your unsaved text will be lost.")}
      </ConfirmDialog>
    </>
  );
}

export function PersonaViewerDialog({
  displayName,
  description,
  content,
  loading,
  error,
  onClose,
  onCopy,
  returnFocusRef,
}: {
  displayName: string;
  description: string;
  content: string;
  loading: boolean;
  error: string | null;
  onClose: () => void;
  onCopy: () => void;
  returnFocusRef?: RefObject<HTMLElement | null>;
}) {
  const { t } = useTranslation();
  const closeRef = useRef<HTMLButtonElement>(null);

  return (
    <Sheet
      labelledBy="persona-view-title"
      onRequestClose={onClose}
      returnFocusRef={returnFocusRef}
      title={displayName}
      footer={
        <>
          <Button
            ref={closeRef}
            variant="ghost"
            className="min-h-11 px-4"
            onClick={onClose}
          >
            {t("Close")}
          </Button>
          <Button className="min-h-11 px-5" onClick={onCopy}>
            {t("Copy to mine")}
          </Button>
        </>
      }
    >
      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4 sm:px-6">
        {description ? (
          <p className="mb-3 text-[13px] leading-relaxed text-[var(--muted-foreground)]">
            {description}
          </p>
        ) : null}
        {loading ? (
          <div className="flex items-center justify-center py-10 text-[var(--muted-foreground)]">
            <Loader2 size={18} className="animate-spin" />
          </div>
        ) : error ? (
          <p role="alert" className="text-[12.5px] text-[var(--destructive)]">
            {error}
          </p>
        ) : (
          <div className="prose-skill text-[13.5px] leading-relaxed text-[var(--foreground)]">
            <PersonaMarkdown content={stripPersonaFrontmatter(content)} />
          </div>
        )}
      </div>
    </Sheet>
  );
}
