"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useEffect, useRef, useState } from "react";
import { ArrowRight, PencilRuler, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { markCourseOutlinePrompted } from "@/lib/course-api";
import { shouldPromptOutline } from "@/lib/course-binding";

/**
 * The one-time outline prompt. A course whose draft path has
 * no modules, once teaching has started, is offered the outline mode — once.
 * Showing it records `outline_prompted_at` (v1.1), so no later conversation
 * of the course asks again. It never blocks: the learner may close it.
 *
 * Once shown it stays for this mount even though the course it was given now
 * reads as prompted; only the learner's own close removes it.
 */
export function CourseOutlinePrompt({
  course,
  moduleCount,
  hasTeachingTurns,
  onEnterOutline,
}: {
  course: {
    course_id: string;
    path_status: string;
    outline_prompted_at: number | null;
  };
  moduleCount: number;
  hasTeachingTurns: boolean;
  onEnterOutline: () => void;
}) {
  const { t } = useTranslation();
  const due = shouldPromptOutline({
    pathStatus: course.path_status,
    moduleCount,
    outlinePromptedAt: course.outline_prompted_at,
    hasTeachingTurns,
  });
  const [shownFor, setShownFor] = useState<string | null>(null);
  const [closed, setClosed] = useState(false);
  const markedRef = useRef<string | null>(null);

  useEffect(() => {
    if (!due || markedRef.current === course.course_id) return;
    markedRef.current = course.course_id;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- latch the prompt for this mount once it is due.
    setShownFor(course.course_id);
    void markCourseOutlinePrompted(course.course_id).catch(() => {
      // Best-effort: the worst case is that a later conversation asks once more.
    });
  }, [course.course_id, due]);

  if (closed || shownFor !== course.course_id) return null;

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--primary)]/25 bg-[var(--primary)]/[0.06] px-4 py-3">
      <div className="flex min-w-0 items-start gap-2.5">
        <PencilRuler className="mt-0.5 h-4 w-4 shrink-0 text-[var(--primary)]" aria-hidden />
        <div className="min-w-0">
          <p className="text-[13px] font-medium text-[var(--foreground)]">
            {t("This course has no outline yet")}
          </p>
          <p className="mt-0.5 text-[12px] leading-5 text-[var(--muted-foreground)]">
            {t("Agree on what to learn with the tutor first, or keep going as you are.")}
          </p>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-1.5">
        <button
          type="button"
          onClick={onEnterOutline}
          className="inline-flex h-9 items-center gap-1.5 rounded-lg bg-[var(--primary)] px-3.5 text-[13px] font-medium text-[var(--primary-foreground)] transition hover:bg-[var(--primary-hover)]"
        >
          {t("Enter outline mode")}
          <ArrowRight className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          onClick={() => setClosed(true)}
          aria-label={t("Close")}
          className="rounded-lg p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--accent)]"
        >
          <X className="h-4 w-4" />
        </button>
      </div>
    </div>
  );
}
