"use client";

/**
 * The course draft beside the planning conversation.
 * MIT-licensed project file (not derived from DeepTutor sources).
 *
 * The conversation keeps only a summary card. Clicking anywhere on the
 * card, or pressing Enter/Space while it has focus, opens the draft page (`CourseDraftPanel`),
 * where the outline and materials are edited and saved. The primary button is 「打开草案」; the ⋯
 * menu holds 「确认创建」 and 「放弃规划」 and never opens the card itself. Abandoning asks through
 * the shared confirm dialog, removes the card, and leaves the conversation — with one quiet line
 * the server appended.
 *
 * The body is one real `<button>` stretched under the content (so Enter/Space work natively and
 * no focusable control sits inside another button); the action controls layer above it.
 *
 * Direct node edits go through `PUT /topics/{id}/map` from the page, which keeps the ids of nodes
 * it keeps. The helpers stay exported from here for existing callers/tests; the
 * implementation lives in `lib/course-draft-outline.ts`.
 *
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Check, Loader2, MoreHorizontal, NotebookPen } from "lucide-react";

import { ConfirmDialog } from "@/components/space/learning/ConfirmDialog";
import { CourseDraftPanel } from "@/components/space/learning/CourseDraftPanel";
import {
  abandonCourseDraft,
  announceCourseDraftChanged,
  confirmCourse,
  fetchCourseDraft,
  isCourseApiError,
  rerankCourseDraft,
  type CourseDraft,
} from "@/lib/course-api";
import { CourseDraftHistory } from "@/lib/course-draft-history";
import {
  attachedFileSources,
  partitionDraftCandidates,
  selectedCandidateCount,
} from "@/lib/course-draft-selection";
import { useMenuPopover } from "@/shared/ui/useMenuPopover";

export { moveItem, newSection, outlineToMap } from "@/lib/course-draft-outline";

export function CourseDraftCard({
  pathId,
  revision,
  sessionId,
  streaming = false,
}: {
  pathId: string;
  /** The path revision on screen; a new one reloads the draft. */
  revision: number;
  /** The conversation the edit summary line belongs to. */
  sessionId?: string | null;
  /** A tutor turn is running; confirm and abandon wait until it ends. */
  streaming?: boolean;
}) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState<CourseDraft | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const [open, setOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [confirm, setConfirm] = useState<"abandon" | null>(null);
  const [abandoned, setAbandoned] = useState(false);
  const cardRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useMenuPopover<HTMLDivElement>(menuOpen, setMenuOpen);
  // The JEV rerank is an explicit POST, asked once when a draft-status course first
  // loads without a JEV ranking; every later load only reads the cache.
  const reranked = useRef<string | null>(null);

  const load = useCallback(async (): Promise<CourseDraft | null> => {
    try {
      let next = await fetchCourseDraft(pathId);
      if (reranked.current !== pathId && next.course?.path_status === "draft" && next.ranker !== "jev") {
        reranked.current = pathId;
        try {
          next = await rerankCourseDraft(pathId);
        } catch {
          // The rerank is an improvement only; the cached (rule-based) draft stays on screen.
        }
      }
      setDraft(next);
      setError(null);
      return next;
    } catch (reason) {
      // A planning artefact that is already gone (abandoned, or the path deleted) is not an error
      // the learner can act on; the conversation simply has no draft card any more.
      if (isCourseApiError(reason) && reason.status === 404) {
        setDraft(null);
        setError(null);
        return null;
      }
      setError(t("The course draft could not be loaded."));
      return null;
    }
  }, [pathId, t]);

  useEffect(() => {
    void load();
  }, [load, revision]);

  const run = async (action: () => Promise<unknown>): Promise<boolean> => {
    setWorking(true);
    setError(null);
    try {
      await action();
      return true;
    } catch (reason) {
      setError(
        isCourseApiError(reason) && reason.status === 409
          ? t("This draft was updated meanwhile; showing the latest version.")
          : t("The change was not saved. Please retry."),
      );
      return false;
    } finally {
      setWorking(false);
    }
  };

  const openDraft = useCallback(() => setOpen(true), []);

  const confirmCreate = async () => {
    if (!draft?.course) return;
    setMenuOpen(false);
    const ok = await run(() => confirmCourse(draft.course!.course_id));
    if (ok) announceCourseDraftChanged({ pathId, kind: "confirmed" });
    await load();
  };

  const abandon = async () => {
    const ok = await run(() => abandonCourseDraft(pathId, sessionId ?? null));
    setConfirm(null);
    if (!ok) return;
    setAbandoned(true);
    setOpen(false);
    announceCourseDraftChanged({ pathId, kind: "abandoned" });
  };

  if (abandoned) return null;
  if (!draft) {
    return error ? (
      <p
        role="alert"
        className="rounded-xl border border-[var(--destructive)]/20 bg-[var(--destructive-surface)] px-3 py-2 text-xs text-[var(--destructive-surface-foreground)]"
      >
        {error}
      </p>
    ) : null;
  }

  const status = draft.course?.path_status ?? "";
  const confirmed = status === "final";
  const confirmable = status === "designing" || (status === "draft" && draft.outline.length > 0);
  const candidates = draft.groups.flatMap((group) => group.candidates);
  const { textbooks, libraries } = partitionDraftCandidates(candidates);
  const attachedBooks = attachedFileSources(draft.attached);
  const version = CourseDraftHistory.version(draft) || 1;
  const edited = CourseDraftHistory.userModified(draft);
  const title = `${t("Course draft")} · v${version}${edited ? ` · ${t("Edited")}` : ""}`;

  return (
    <>
      <section
        data-course-draft-card=""
        className="relative rounded-xl border border-[var(--border)] bg-[var(--card)] px-4 py-3 transition-colors hover:border-[var(--ring)]"
      >
        {/* The whole body is this button: click, Enter and Space open the draft. The content above
            ignores pointer events except on the action controls, which are siblings of this
            button — never children — so the card nests no interactive element inside another. */}
        <button
          ref={cardRef}
          type="button"
          data-course-draft-open=""
          aria-label={`${title} — ${t("Open the draft")}`}
          onClick={() => {
            if (menuOpen) {
              setMenuOpen(false);
              return;
            }
            openDraft();
          }}
          className="absolute inset-0 cursor-pointer rounded-xl outline-hidden focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)]"
        />
        <div className="pointer-events-none relative flex flex-wrap items-center gap-2.5">
          <span
            aria-hidden
            className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-lg ${
              confirmed
                ? "bg-[var(--success-surface)] text-[var(--success)]"
                : "bg-[var(--primary)]/10 text-[var(--primary)]"
            }`}
          >
            {confirmed ? <Check className="h-4 w-4" /> : <NotebookPen className="h-4 w-4" />}
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-[13px] font-medium text-[var(--foreground)]">{title}</p>
            <p className="mt-0.5 truncate text-[12px] text-[var(--muted-foreground)]">
              {t("{{sections}} sections · {{books}} textbooks · {{libraries}} knowledge bases", {
                sections: draft.outline.length,
                books: selectedCandidateCount(textbooks) + attachedBooks.length,
                libraries: selectedCandidateCount(libraries),
              })}
            </p>
          </div>
          {confirmed ? (
            <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-[var(--success-surface)] px-2 py-0.5 text-[11px] text-[var(--success)]">
              <Check className="h-3 w-3" aria-hidden />
              {t("Confirmed")}
            </span>
          ) : (
            <span className="pointer-events-auto flex shrink-0 items-center gap-2.5">
              <button
                type="button"
                onClick={openDraft}
                className="inline-flex h-11 shrink-0 items-center rounded-xl bg-[var(--primary)] px-3.5 text-[13px] font-medium text-[var(--primary-foreground)] sm:h-9"
              >
                {t("Open the draft")}
              </button>
              <div ref={menuRef} className="relative shrink-0">
                <button
                  type="button"
                  aria-label={t("Draft options")}
                  aria-haspopup="menu"
                  aria-expanded={menuOpen}
                  onClick={() => setMenuOpen((value) => !value)}
                  className="inline-flex h-11 w-11 items-center justify-center rounded-xl text-[var(--muted-foreground)] hover:bg-[var(--accent)] sm:h-9 sm:w-9"
                >
                  <MoreHorizontal className="h-4 w-4" />
                </button>
                {menuOpen ? (
                  <div
                    role="menu"
                    className="absolute right-0 top-full z-20 mt-1.5 w-44 rounded-xl border border-[var(--border)] bg-[var(--popover)] p-1.5 text-[var(--popover-foreground)] shadow-xl"
                  >
                    {confirmable ? (
                      <button
                        type="button"
                        role="menuitem"
                        disabled={working || streaming}
                        onClick={() => void confirmCreate()}
                        className="flex min-h-11 w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[12px] hover:bg-[var(--accent)] disabled:opacity-40"
                      >
                        <Check className="h-3.5 w-3.5" aria-hidden />
                        {t("Confirm creation")}
                      </button>
                    ) : null}
                    <button
                      type="button"
                      role="menuitem"
                      disabled={working || streaming}
                      onClick={() => {
                        setMenuOpen(false);
                        setConfirm("abandon");
                      }}
                      className="flex min-h-11 w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-[12px] text-[var(--destructive)] hover:bg-[var(--destructive)]/10 disabled:opacity-40"
                    >
                      {t("Abandon planning")}
                    </button>
                  </div>
                ) : null}
              </div>
              {working ? (
                <Loader2 className="h-4 w-4 shrink-0 animate-spin text-[var(--muted-foreground)]" />
              ) : null}
            </span>
          )}
        </div>
        {error ? (
          <p role="alert" className="pointer-events-none relative mt-2 text-[12px] text-[var(--destructive)]">
            {error}
          </p>
        ) : null}
      </section>

      {open ? (
        <CourseDraftPanel
          draft={draft}
          sessionId={sessionId ?? null}
          busy={working}
          streaming={streaming}
          onClose={() => setOpen(false)}
          onReload={load}
          onAbandoned={() => {
            setAbandoned(true);
            setOpen(false);
          }}
          returnFocusRef={cardRef}
        />
      ) : null}

      {confirm === "abandon" ? (
        <ConfirmDialog
          title={t("Abandon planning?")}
          description={t(
            "The course will not be created and the draft will be removed. This conversation stays.",
          )}
          confirmLabel={t("Abandon planning")}
          cancelLabel={t("Cancel")}
          destructive
          busy={working}
          returnFocusRef={cardRef}
          onConfirm={() => void abandon()}
          onClose={() => setConfirm(null)}
        />
      ) : null}
    </>
  );
}
