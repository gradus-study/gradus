"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import {
  DisciplineFields,
} from "@/components/chat/home/CourseCreateForm";
import { listCourses, type Course } from "@/lib/course-api";
import { useDisciplineLabel } from "@/hooks/useAcademicMetadata";
import { AcademicMetadataRetry } from "@/components/AcademicMetadataRetry";

/** What the wizard's course step has settled on. */
export type TopicCourseChoice =
  | { kind: "new"; canonicalName: string; discipline: string; disciplineSub: string }
  | { kind: "existing"; course: Course | null };

export function topicCourseReady(choice: TopicCourseChoice): boolean {
  return choice.kind === "new"
    ? Boolean(choice.canonicalName.trim() && choice.discipline)
    : Boolean(choice.course);
}

/**
 * A new topic is a course's path, so the wizard asks which course.
 *
 * A new course is created with the topic as its path. An existing course
 * already has its one path; picking it opens that path instead of
 * creating a second one, and says so before confirming when the learner had
 * entered a goal or materials (product decision).
 */
export function TopicCourseStep({
  choice,
  hasInput,
  onChange,
}: {
  choice: TopicCourseChoice;
  /** The learner entered a goal or chose materials in the earlier steps. */
  hasInput: boolean;
  onChange: (choice: TopicCourseChoice) => void;
}) {
  const { t } = useTranslation();
  const disciplineLabel = useDisciplineLabel();
  const [courses, setCourses] = useState<Course[] | null>(null);

  useEffect(() => {
    let active = true;
    void listCourses({ status: "active" })
      .then((result) => {
        if (active) setCourses(result.courses ?? []);
      })
      .catch(() => {
        if (active) setCourses([]);
      });
    return () => {
      active = false;
    };
  }, []);

  const tab = (kind: TopicCourseChoice["kind"], label: string) => (
    <button
      type="button"
      aria-pressed={choice.kind === kind}
      onClick={() =>
        onChange(
          kind === "new"
            ? { kind: "new", canonicalName: "", discipline: "", disciplineSub: "" }
            : { kind: "existing", course: null },
        )
      }
      className={`flex h-8 items-center rounded-md px-3 text-xs font-medium transition ${
        choice.kind === kind
          ? "bg-[var(--background)] text-[var(--foreground)] shadow-sm"
          : "text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
      }`}
    >
      {label}
    </button>
  );

  return (
    <div className="space-y-4">
      <p className="text-sm leading-6 text-[var(--muted-foreground)]">
        {t("Every topic belongs to a course. Its conversations, practice and review are kept together under that course.")}
      </p>
      <div className="inline-flex items-center gap-0.5 rounded-lg bg-[var(--muted)] p-0.5">
        {tab("new", t("New course"))}
        {tab("existing", t("One of my courses"))}
      </div>
      {choice.kind === "new" ? (
        <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
          <label className="block min-w-0 flex-[2]">
            <span className="text-[10.5px] text-[var(--muted-foreground)]">{t("Course name")}</span>
            <input
              value={choice.canonicalName}
              maxLength={80}
              onChange={(event) => onChange({ ...choice, canonicalName: event.target.value })}
              placeholder={t("e.g. Linear algebra")}
              className="mt-1 h-9 w-full rounded-lg border border-[var(--border)] bg-[var(--background)] px-2.5 text-[12.5px] outline-hidden focus:border-[var(--ring)]"
            />
          </label>
          <DisciplineFields
            discipline={choice.discipline}
            disciplineSub={choice.disciplineSub}
            onDiscipline={(discipline) => onChange({ ...choice, discipline, disciplineSub: "" })}
            onDisciplineSub={(disciplineSub) => onChange({ ...choice, disciplineSub })}
          />
        </div>
      ) : (
        <div className="space-y-2">
          {courses === null ? (
            <p className="text-xs text-[var(--muted-foreground)]">{t("Loading…")}</p>
          ) : courses.length === 0 ? (
            <p className="text-xs text-[var(--muted-foreground)]">{t("No courses yet.")}</p>
          ) : (
            <ul className="max-h-56 space-y-1 overflow-y-auto">
              {courses.map((course) => (
                <li key={course.course_id}>
                  <button
                    type="button"
                    aria-pressed={choice.course?.course_id === course.course_id}
                    onClick={() => onChange({ kind: "existing", course })}
                    className={`flex w-full items-center justify-between gap-3 rounded-lg px-3 py-2 text-left text-[13px] transition ${
                      choice.course?.course_id === course.course_id
                        ? "bg-[var(--primary)]/10 text-[var(--foreground)]"
                        : "hover:bg-[var(--accent)]"
                    }`}
                  >
                    <span className="min-w-0 truncate">{course.canonical_name}</span>
                    <span className="shrink-0 text-[11px] text-[var(--muted-foreground)]">
                      {disciplineLabel(course.discipline)}
                    </span>
                  </button>
                  <AcademicMetadataRetry />
                </li>
              ))}
            </ul>
          )}
          {choice.course && hasInput ? (
            // Never drop the learner's input silently.
            <p
              role="status"
              className="rounded-xl border border-amber-500/30 bg-amber-500/[0.08] px-3 py-2 text-xs leading-5 text-[var(--foreground)]"
            >
              {t("This course already has a learning path. Its existing path will open; the goal and materials entered here will not be merged.")}
            </p>
          ) : null}
        </div>
      )}
    </div>
  );
}
