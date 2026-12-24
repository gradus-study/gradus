"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useEffect, useRef, useState } from "react";
import { Loader2, Search, X } from "lucide-react";
import { useTranslation } from "react-i18next";

import { useModalDialog } from "@/hooks/useModalDialog";
import { useDisciplineLabel } from "@/hooks/useAcademicMetadata";
import { AcademicMetadataRetry } from "@/components/AcademicMetadataRetry";
import { listCourses, putCourseBinding, type Course } from "@/lib/course-api";
import { bindingModeFor } from "@/lib/course-binding";

import {
  CourseCreateForm,
  courseErrorMessage,
  useAdoptCoursePath,
} from "./CourseCreateForm";

export type CoursePickerBindingState = "none" | "pending" | "declined" | "bound";

const SEARCH_DEBOUNCE_MS = 250;

/**
 * Choosing the course a conversation belongs to: search the
 * active courses, pick one, or create one. Picking submits at once — an open
 * choice (`none`, `pending`, `declined`) resolves; a bound conversation is
 * corrected. Either way the conversation then moves to its course's path.
 */
export function CoursePickerDialog({
  open,
  sessionId,
  bindingState,
  proposalId,
  disabled = false,
  currentCourseId,
  onClose,
  onChanged,
}: {
  open: boolean;
  sessionId: string;
  bindingState: CoursePickerBindingState;
  /** The card this choice answers, when it was opened from one. */
  proposalId?: string;
  /** True while a turn streams. */
  disabled?: boolean;
  /** Listed as current and not offered as a choice. */
  currentCourseId?: string;
  onClose: () => void;
  onChanged?: () => void;
}) {
  if (!open) return null;
  return (
    <PickerBody
      sessionId={sessionId}
      bindingState={bindingState}
      proposalId={proposalId}
      disabled={disabled}
      currentCourseId={currentCourseId}
      onClose={onClose}
      onChanged={onChanged}
    />
  );
}

function PickerBody({
  sessionId,
  bindingState,
  proposalId,
  disabled,
  currentCourseId,
  onClose,
  onChanged,
}: {
  sessionId: string;
  bindingState: CoursePickerBindingState;
  proposalId?: string;
  disabled: boolean;
  currentCourseId?: string;
  onClose: () => void;
  onChanged?: () => void;
}) {
  const { t } = useTranslation();
  const disciplineLabel = useDisciplineLabel();
  const redirect = useAdoptCoursePath();
  const [query, setQuery] = useState("");
  const [courses, setCourses] = useState<Course[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [formBusy, setFormBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Escape and the backdrop must not close the picker while a choice or the
  // embedded create form (lookup, create) is in flight.
  const closeBlocked = busy || formBusy;
  const dialogRef = useModalDialog(onClose, closeBlocked);
  const requestRef = useRef(0);
  const firstSearchRef = useRef(true);

  useEffect(() => {
    const request = ++requestRef.current;
    setLoading(true);
    const search = () => {
      void listCourses({ q: query.trim(), status: "active" })
        .then((result) => {
          if (request !== requestRef.current) return;
          setCourses(result.courses ?? []);
          setError(null);
        })
        .catch((reason: unknown) => {
          if (request === requestRef.current) setError(courseErrorMessage(t, reason));
        })
        .finally(() => {
          if (request === requestRef.current) setLoading(false);
        });
    };
    // The opening list loads at once; typing is debounced.
    if (firstSearchRef.current) {
      firstSearchRef.current = false;
      search();
      return;
    }
    const timer = window.setTimeout(search, SEARCH_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [query, t]);

  const locked = disabled || busy;

  const choose = async (course: Course) => {
    if (locked) return;
    setBusy(true);
    setError(null);
    try {
      await putCourseBinding(sessionId, {
        course_id: course.course_id,
        mode: bindingModeFor(bindingState),
        ...(proposalId ? { proposal_id: proposalId } : {}),
      });
      onChanged?.();
      await redirect(sessionId, course);
      onClose();
    } catch (reason) {
      setError(courseErrorMessage(t, reason));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-[60] flex items-end justify-center bg-[var(--overlay)] p-0 backdrop-blur-[2px] sm:items-center sm:p-5"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !closeBlocked) onClose();
      }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="course-picker-title"
        tabIndex={-1}
        className="flex max-h-[88dvh] w-full max-w-lg flex-col overflow-hidden rounded-t-[22px] border border-[var(--border)] bg-[var(--card)] shadow-2xl outline-hidden sm:rounded-xl"
      >
        <header className="flex items-center justify-between gap-3 border-b border-[var(--border)] px-5 py-3.5">
          <h2 id="course-picker-title" className="text-[15px] font-semibold">
            {bindingState === "bound" ? t("Change course") : t("Choose a course")}
          </h2>
          <button
            type="button"
            onClick={onClose}
            disabled={closeBlocked}
            aria-label={t("Close")}
            className="rounded-lg p-1.5 text-[var(--muted-foreground)] hover:bg-[var(--accent)] disabled:opacity-40"
          >
            <X className="h-4 w-4" />
          </button>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          <label className="flex h-9 items-center gap-2 rounded-lg border border-[var(--border)] bg-[var(--background)] px-2.5 focus-within:border-[var(--ring)]">
            <Search className="h-3.5 w-3.5 text-[var(--muted-foreground)]" aria-hidden />
            <input
              type="search"
              value={query}
              data-modal-initial-focus
              onChange={(event) => setQuery(event.target.value)}
              placeholder={t("Search courses")}
              aria-label={t("Search courses")}
              className="min-w-0 flex-1 bg-transparent text-[12.5px] outline-hidden"
            />
          </label>
          <ul className="mt-3 space-y-1">
            {courses.map((course) => {
              const current = course.course_id === currentCourseId;
              return (
                <li key={course.course_id}>
                  <button
                    type="button"
                    disabled={locked || current}
                    onClick={() => void choose(course)}
                    className="flex w-full items-center justify-between gap-3 rounded-lg px-3 py-2 text-left text-[13px] hover:bg-[var(--accent)] disabled:cursor-not-allowed disabled:opacity-60"
                  >
                    <span className="min-w-0 truncate text-[var(--foreground)]">
                      {course.canonical_name}
                    </span>
                    <span className="shrink-0 text-[11px] text-[var(--muted-foreground)]">
                      {current ? t("Current") : disciplineLabel(course.discipline)}
                    </span>
                  </button>
                  <AcademicMetadataRetry />
                </li>
              );
            })}
          </ul>
          {loading ? (
            <div className="flex justify-center py-3">
              <Loader2 className="h-4 w-4 animate-spin text-[var(--muted-foreground)]" />
            </div>
          ) : courses.length === 0 ? (
            <p className="py-3 text-center text-[12px] text-[var(--muted-foreground)]">
              {query.trim() ? t("No course matches.") : t("No courses yet.")}
            </p>
          ) : null}
          {error && (
            <p role="alert" className="mt-2 text-[11.5px] text-red-600 dark:text-red-400">
              {error}
            </p>
          )}
          <div className="mt-4 border-t border-[var(--border)] pt-4">
            <div className="mb-2 text-[12px] font-medium text-[var(--foreground)]">
              {t("Or create a course")}
            </div>
            <CourseCreateForm
              sessionId={sessionId}
              proposalId={proposalId}
              bindingState={bindingState}
              disabled={disabled}
              onBusyChange={setFormBusy}
              onDone={() => {
                onChanged?.();
                onClose();
              }}
            />
          </div>
        </div>
      </div>
    </div>
  );
}
