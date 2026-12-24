// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";

import { courseErrorMessage } from "@/components/chat/home/CourseCreateForm";
import { ArchivedCourseRow } from "@/components/space/ArchiveRows";
import { listCourses, restoreCourse, type Course } from "@/lib/course-api";
import { EMPTY_COURSE_MAP, fetchCourseMap, type CourseMap } from "@/lib/course-map-api";
import { formatRelativeTime } from "@/lib/relative-time";
import type { SessionSummary } from "@/lib/session-api";
import { displaySessionTitle } from "@/lib/session-title";

import { courseSessions, timeMs } from "@/features/ui-layout/tm/learning/my-learning";

/**
 * Archived courses: each with the conversations it took out of
 * the sidebar. A conversation opens and can be continued in place; restoring
 * the course brings it and its conversations back. A conversation archived
 * on its own stays in the list below this one.
 */
export interface ArchivedCourseData {
  courses: Course[];
  map: CourseMap;
  /** The read failed; the section says so and offers to try again. */
  failed: boolean;
}

/** Read by the archive page together with its conversations (one load, no later shift). */
export async function loadArchivedCourses(): Promise<ArchivedCourseData> {
  try {
    const [courses, map] = await Promise.all([
      listCourses({ status: "archived" }).then((result) => result.courses ?? []),
      fetchCourseMap(),
    ]);
    return { courses, map, failed: false };
  } catch {
    return { courses: [], map: EMPTY_COURSE_MAP, failed: true };
  }
}

export function ArchivedCourses({
  data,
  sessions,
  onOpen,
  onChanged,
}: {
  data: ArchivedCourseData;
  sessions: readonly SessionSummary[];
  onOpen: (sessionId: string) => void;
  /** After a restore or a retry: the page reads everything again. */
  onChanged: () => void;
}) {
  const { t, i18n } = useTranslation();
  const { courses, map, failed } = data;
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");

  const groups = useMemo(
    () =>
      courses
        .map((course) => ({ course, sessions: courseSessions(course.course_id, map, sessions) }))
        .sort((a, b) => timeMs(b.course.updated_at) - timeMs(a.course.updated_at)),
    [courses, map, sessions],
  );

  const restore = async (course: Course) => {
    if (busy) return;
    setBusy(course.course_id);
    setError("");
    try {
      await restoreCourse(course.course_id);
      onChanged();
    } catch (reason) {
      setError(courseErrorMessage(t, reason));
    } finally {
      setBusy(null);
    }
  };

  // Nothing to show without an archived course (or a failure to say so).
  if (!failed && !groups.length) return null;

  return (
    <section aria-labelledby="archived-courses" className="mb-8">
      <h2 id="archived-courses" className="mb-2 px-1 text-[13px] font-semibold text-[var(--foreground)]">
        {t("shell.archive.courses")}
      </h2>
      {failed ? (
        <p role="alert" className="px-1 text-[12.5px] text-[var(--muted-foreground)]">
          {t("shell.archive.coursesFailed")}{" "}
          <button type="button" className="underline underline-offset-2" onClick={onChanged}>
            {t("shell.retry")}
          </button>
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="mb-2 px-1 text-[12.5px] text-red-600 dark:text-red-400">
          {error}
        </p>
      ) : null}
      <div className="flex flex-col gap-3">
        {groups.map(({ course, sessions: rows }) => (
          <div key={course.course_id} className="rounded-xl border border-[var(--border)]/60 px-3">
            <ArchivedCourseRow
              course={course}
              conversationCount={rows.length}
              restoring={busy === course.course_id}
              disabled={Boolean(busy)}
              onRestore={(target) => void restore(target)}
            />
            {rows.length > 0 && (
              <ul aria-label={course.canonical_name} className="border-t border-[var(--border)]/50 pb-1">
                {rows.map((session) => (
                  <li key={session.session_id}>
                    <button
                      type="button"
                      onClick={() => onOpen(session.session_id)}
                      className="flex w-full min-w-0 items-center gap-3 rounded-lg px-1 py-2 text-left hover:bg-[var(--muted)]"
                    >
                      <span className="min-w-0 flex-1 truncate text-[13px] text-[var(--foreground)]">
                        {displaySessionTitle(session.title, t("New chat"))}
                      </span>
                      <span className="shrink-0 text-[11.5px] text-[var(--muted-foreground)]">
                        {formatRelativeTime(timeMs(session.updated_at) / 1000, i18n.language)}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        ))}
      </div>
    </section>
  );
}
