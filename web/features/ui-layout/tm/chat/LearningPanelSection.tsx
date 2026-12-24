// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import { MASTERY_MODES, MASTERY_MODE_LABELS, type MasteryMode } from "@/lib/mastery-mode";

/**
 * Learning mode's part of the side panel (the same panel /chat opens):
 * the course's outline with progress, and the conversation type (outline /
 * study / review). A conversation not yet in a course says so instead.
 */
export function LearningPanelSection({
  course,
}: {
  /** Null for a conversation not in a course yet. */
  course: {
    mode: MasteryMode;
    onMode: (mode: MasteryMode) => void;
    /** A turn is running: its tool surface was decided when it started. */
    modeDisabled: boolean;
    progress: { done: number; total: number };
    outline: ReactNode;
  } | null;
}) {
  const { t } = useTranslation();
  return (
    <section className="tm-learning-panel" aria-labelledby="tm-learning-panel-title">
      <div className="tm-learning-panel-head">
        <h2 id="tm-learning-panel-title" className="tm-learning-panel-title">
          {t("shell.study.outline")}
        </h2>
        {course ? <span className="tm-menu-count">{`${course.progress.done}/${course.progress.total}`}</span> : null}
      </div>
      {course ? (
        <>
          <div role="radiogroup" aria-label={t("shell.study.tutorMode")} className="tm-segmented tm-learning-modes">
            {MASTERY_MODES.map((candidate) => {
              const checked = candidate === course.mode;
              return (
                <button
                  key={candidate}
                  type="button"
                  role="radio"
                  aria-checked={checked}
                  disabled={course.modeDisabled && !checked}
                  onClick={() => {
                    if (!checked) course.onMode(candidate);
                  }}
                >
                  {t(MASTERY_MODE_LABELS[candidate])}
                </button>
              );
            })}
          </div>
          <div className="tm-learning-outline">{course.outline}</div>
        </>
      ) : (
        <p className="tm-learning-panel-empty">{t("shell.study.notInCourse")}</p>
      )}
    </section>
  );
}
