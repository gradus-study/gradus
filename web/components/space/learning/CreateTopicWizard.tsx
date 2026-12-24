"use client";
// Modified by the Gradus project, 2026.

import { useState, type RefObject } from "react";
import { useTranslation } from "react-i18next";
import { AlertCircle, Loader2, Sparkles, X } from "lucide-react";

import { useModalDialog } from "@/hooks/useModalDialog";
import { type MasteryTopic } from "@/lib/learning-api";
import { type Course } from "@/lib/course-api";
import Tooltip from "@/shared/ui/Tooltip";
import { DisciplineFields } from "@/components/chat/home/CourseCreateForm";
import {
  COURSE_NAME_LIMIT,
  useCourseCreation,
} from "./useCourseCreation";

export { provisionalCourseName } from "./useCourseCreation";

/**
 * Creating a course: name it (or not), pick its discipline, say what you want
 * to learn, and start planning.
 *
 * There is no materials step and no outline editor here any more. The planning
 * conversation that opens next recommends the textbooks and libraries and
 * drafts the learning path; the learner adjusts both on the draft card or by
 * talking, and confirms there. The outline form editor removed earlier
 * (see the previous header of this file) comes back on that draft card, not
 * in this dialog.
 *
 * "Track as a course" is the switch the merged folder/course dialog will carry.
 * Plain folders do not exist yet, so without an `onCreateFolder`
 * handler the switch stays on.
 */
export function CreateTopicWizard({
  onClose,
  onCreated,
  onOpenCourse,
  onCreateFolder,
  returnFocusRef,
}: {
  onClose: () => void;
  onCreated: (topic: MasteryTopic) => void;
  /** The chosen name is already a course: open it instead. */
  onOpenCourse: (course: Course) => void;
  /** Creates a plain folder when the switch is off; absent = courses only. */
  onCreateFolder?: (name: string) => void;
  returnFocusRef: RefObject<HTMLElement | null>;
}) {
  const { t } = useTranslation();
  const [asCourse, setAsCourse] = useState(true);
  const {
    name,
    setName,
    discipline,
    setDiscipline,
    disciplineSub,
    setDisciplineSub,
    goal,
    setGoal,
    busy,
    error,
    existingCourse,
    ready: courseReady,
    submit,
  } = useCourseCreation({ onCreated });
  const dialogRef = useModalDialog(onClose, busy, returnFocusRef);
  const folderAvailable = Boolean(onCreateFolder);
  const ready = asCourse
    ? courseReady
    : Boolean(name.trim() && folderAvailable);

  const create = async () => {
    if (!asCourse) {
      if (onCreateFolder && name.trim()) onCreateFolder(name.trim());
      return;
    }
    await submit();
  };

  const fieldClass =
    "mt-1 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-2.5 text-[13px] outline-hidden focus:border-[var(--ring)]";

  return (
    <div
      className="fixed inset-0 z-50 flex items-end justify-center bg-[var(--overlay)] p-0 backdrop-blur-[2px] sm:items-center sm:p-6"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="create-topic-title"
        tabIndex={-1}
        className="flex max-h-[94dvh] w-full max-w-lg flex-col overflow-hidden rounded-t-[26px] border border-[var(--border)] bg-[var(--card)] shadow-2xl outline-hidden sm:max-h-[88dvh] sm:rounded-xl"
      >
        <header className="flex items-start justify-between border-b border-[var(--border)] px-5 py-4 sm:px-6">
          <h2
            id="create-topic-title"
            className="text-lg font-semibold tracking-tight text-[var(--foreground)]"
          >
            {asCourse ? t("New course") : t("New folder")}
          </h2>
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            aria-label={t("Close")}
            className="rounded-lg p-2 text-[var(--muted-foreground)] hover:bg-[var(--accent)] disabled:opacity-40"
          >
            <X className="h-4 w-4" />
          </button>
        </header>

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-5 sm:px-6">
          <label className="block">
            <span className="text-[11px] text-[var(--muted-foreground)]">
              {asCourse ? t("Course name (optional)") : t("Name")}
            </span>
            <input
              value={name}
              maxLength={COURSE_NAME_LIMIT}
              onChange={(event) => setName(event.target.value)}
              placeholder={t("e.g. Linear algebra")}
              className={`${fieldClass} h-9`}
              data-modal-initial-focus
            />
          </label>

          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="text-[13px] font-medium text-[var(--foreground)]">
                {t("Track as a course")}
              </p>
              <p className="mt-0.5 text-[11.5px] leading-5 text-[var(--muted-foreground)]">
                {t("A course gets a learning path, tracks mastery and schedules review.")}
              </p>
            </div>
            <Tooltip
              label={t("Plain folders are not available yet.")}
              suppressed={folderAvailable}
            >
              <button
                type="button"
                role="switch"
                aria-checked={asCourse}
                aria-label={t("Track as a course")}
                disabled={busy || (!folderAvailable && asCourse)}
                onClick={() => setAsCourse((value) => !value)}
                className={`relative mt-0.5 h-5 w-9 shrink-0 rounded-full transition disabled:cursor-not-allowed ${
                  asCourse ? "bg-[var(--primary)]" : "bg-[var(--muted)]"
                }`}
              >
                <span
                  className={`absolute top-0.5 h-4 w-4 rounded-full bg-[var(--background)] shadow transition ${
                    asCourse ? "left-[18px]" : "left-0.5"
                  }`}
                />
              </button>
            </Tooltip>
          </div>

          {asCourse ? (
            <>
              <div className="flex flex-col gap-3 sm:flex-row">
                <DisciplineFields
                  discipline={discipline}
                  disciplineSub={disciplineSub}
                  disabled={busy}
                  creationOnly
                  onDiscipline={(value) => {
                    setDiscipline(value);
                    setDisciplineSub("");
                  }}
                  onDisciplineSub={setDisciplineSub}
                />
              </div>
              <label className="block">
                <span className="text-[11px] text-[var(--muted-foreground)]">
                  {t("Learning goal")}
                </span>
                <textarea
                  value={goal}
                  rows={3}
                  maxLength={2000}
                  onChange={(event) => setGoal(event.target.value)}
                  placeholder={t(
                    "e.g. The final exam, with a focus on time-domain analysis and stability",
                  )}
                  className={`${fieldClass} resize-none py-2 leading-5`}
                />
              </label>
            </>
          ) : null}

          {error && (
            <div className="flex items-start gap-2 rounded-xl border border-red-500/20 bg-red-500/[0.06] p-3 text-xs leading-5 text-red-700 dark:text-red-300">
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span className="min-w-0 flex-1">{error}</span>
              {existingCourse ? (
                <button
                  type="button"
                  onClick={() => onOpenCourse(existingCourse)}
                  className="shrink-0 font-medium underline"
                >
                  {t("Open “{{name}}”", { name: existingCourse.canonical_name })}
                </button>
              ) : null}
            </div>
          )}
        </div>

        <footer className="flex items-center justify-end gap-2 border-t border-[var(--border)] px-5 py-4 sm:px-6">
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            className="inline-flex h-10 items-center rounded-xl px-3 text-sm text-[var(--muted-foreground)] hover:bg-[var(--accent)] disabled:opacity-40"
          >
            {t("Cancel")}
          </button>
          <button
            type="button"
            onClick={() => void create()}
            disabled={busy || !ready}
            className="inline-flex h-10 items-center gap-2 rounded-xl bg-[var(--primary)] px-4 text-sm font-medium text-[var(--primary-foreground)] disabled:cursor-not-allowed disabled:opacity-40"
          >
            {busy ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : asCourse ? (
              <Sparkles className="h-4 w-4" />
            ) : null}
            {busy
              ? t("Creating…")
              : asCourse
                ? t("Start planning the course")
                : t("Create")}
          </button>
        </footer>
      </div>
    </div>
  );
}
