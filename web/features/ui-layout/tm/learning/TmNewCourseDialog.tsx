// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useId, useRef, type RefObject } from "react";
import { useRouter } from "next/navigation";
import { AlertCircle, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useAcademicMetadata } from "@/hooks/useAcademicMetadata";
import {
  COURSE_NAME_LIMIT,
  useCourseCreation,
  useCoursePlanningHandoff,
} from "@/components/space/learning/useCourseCreation";
import { useModalDialog } from "@/hooks/useModalDialog";
import { courseDetailRoute } from "@/lib/learning-routes";
import { Button } from "@/shared/ui";

/**
 * Creating a course inside the Gradus shell, from "My learning"
 * or the sidebar's course section — the same dialog in place, no page jump.
 * One step, in the order the learner thinks: the discipline, what they want
 * to learn, then a name only if they want one (the goal names the course
 * otherwise). The form rules and the creation itself are the shared
 * `useCourseCreation`; this component is only their layout. Success opens
 * the course's outline planning conversation; a failure stays here, said in
 * the learner's words, and can be retried.
 */
export function TmNewCourseDialog({
  onClose,
  returnFocusRef,
  onNavigate,
}: {
  onClose: () => void;
  returnFocusRef: RefObject<HTMLElement | null>;
  /** The shell is leaving this page (the drawer closes on a phone). */
  onNavigate?: () => void;
}) {
  const { t } = useTranslation();
  const { data, failed, retry } = useAcademicMetadata();
  const router = useRouter();
  const titleId = useId();
  const openPlanning = useCoursePlanningHandoff();
  const {
    name,
    setName,
    discipline,
    setDiscipline,
    goal,
    setGoal,
    busy,
    error,
    existingCourse,
    ready,
    submit,
  } = useCourseCreation({
    onCreated: (topic) => {
      onClose();
      onNavigate?.();
      openPlanning(topic);
    },
  });
  const dialogRef = useModalDialog(onClose, busy, returnFocusRef);
  const awaitingInitialFocus = useRef(true);
  useEffect(() => {
    if (!data || !awaitingInitialFocus.current) return;
    awaitingInitialFocus.current = false;
    dialogRef.current?.querySelector<HTMLElement>("[data-modal-initial-focus]")?.focus();
  }, [data, dialogRef]);

  const openExisting = () => {
    if (!existingCourse) return;
    onClose();
    onNavigate?.();
    router.push(courseDetailRoute(existingCourse.course_id));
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
        onKeyDownCapture={() => {
          awaitingInitialFocus.current = false;
        }}
        onPointerDownCapture={() => {
          awaitingInitialFocus.current = false;
        }}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className="tm-dialog"
      >
        <header className="tm-dialog-head">
          <h2 id={titleId} className="tm-dialog-title">
            {t("New course")}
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
          <fieldset className="tm-field">
            <legend className="tm-field-label">{t("Discipline")}</legend>
            <div className="tm-chips">
              {data?.create_subjects.map((value, index) => (
                <label key={value} className="tm-chip">
                  <input
                    type="radio"
                    name="tm-course-discipline"
                    value={value}
                    checked={discipline === value}
                    disabled={busy}
                    required
                    data-modal-initial-focus={index === 0 || undefined}
                    onChange={() => setDiscipline(value)}
                  />
                  <span>
                    {t(data.subjects.find((subject) => subject.value === value)?.label ?? value)}
                  </span>
                </label>
              ))}
              {!data && (
                <p role="status">{t(failed ? "shell.learning.loadFailed" : "Loading…")}</p>
              )}
              {failed && (
                <button type="button" className="tm-link-button" onClick={retry}>
                  {t("shell.retry")}
                </button>
              )}
            </div>
          </fieldset>

          <label className="tm-field block">
            <span className="tm-field-label">{t("Learning goal")}</span>
            <textarea
              className="tm-input tm-dialog-goal"
              value={goal}
              rows={3}
              maxLength={2000}
              required
              disabled={busy}
              placeholder={t("shell.course.goalPlaceholder")}
              onChange={(event) => setGoal(event.target.value)}
            />
          </label>

          <div className="tm-field">
            <label className="block">
              <span className="tm-field-label">{t("Course name (optional)")}</span>
              <input
                className="tm-input"
                value={name}
                maxLength={COURSE_NAME_LIMIT}
                disabled={busy}
                placeholder={t("shell.course.namePlaceholder")}
                onChange={(event) => setName(event.target.value)}
              />
            </label>
            {existingCourse ? (
              <button type="button" className="tm-link-button tm-dialog-duplicate" onClick={openExisting}>
                {t("shell.course.duplicate", { name: existingCourse.canonical_name })}
              </button>
            ) : null}
          </div>

          {error ? (
            <p className="tm-dialog-error" role="alert">
              <AlertCircle size={14} strokeWidth={1.8} aria-hidden />
              <span>{error}</span>
            </p>
          ) : null}
        </div>

        <footer className="tm-dialog-foot">
          <Button variant="ghost" disabled={busy} onClick={onClose}>
            {t("Cancel")}
          </Button>
          <Button loading={busy} disabled={!ready} onClick={() => void submit()}>
            {busy ? t("Creating…") : t("Start planning the course")}
          </Button>
        </footer>
      </div>
    </div>
  );
}
