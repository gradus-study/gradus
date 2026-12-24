"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useState } from "react";
import { BookMarked, ChevronDown } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { CourseSessionView } from "@/lib/course-api";
import { courseBindingState } from "@/lib/course-binding";
import Tooltip from "@/shared/ui/Tooltip";

import { CoursePickerDialog } from "./CoursePickerDialog";

/**
 * The header's course entry: always present. A bound
 * conversation shows its course; any other shows "not filed · choose". Either
 * opens the course picker, which resolves an open choice or corrects a bound
 * one. Disabled while a turn streams and before the conversation
 * exists on the server.
 */
export function CourseHeaderEntry({
  sessionId,
  view,
  disabled = false,
  className = "",
}: {
  sessionId: string | null;
  view: CourseSessionView | null;
  disabled?: boolean;
  className?: string;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const state = courseBindingState(view?.binding);
  const course = state === "bound" ? view?.course ?? null : null;
  const label = course ? course.canonical_name : t("Not filed under a course · choose");
  const blocked = disabled || !sessionId;

  return (
    <>
      <Tooltip
        label={
          !sessionId
            ? t("Send a message first; then choose its course.")
            : course
              ? t("Change course")
              : t("Choose a course")
        }
        side="bottom"
      >
        <button
          type="button"
          onClick={() => setOpen(true)}
          disabled={blocked}
          data-course-entry
          className={`inline-flex h-8 max-w-[220px] items-center gap-1.5 rounded-lg px-2 text-[12.5px] transition-colors hover:bg-[var(--muted)]/60 disabled:cursor-not-allowed disabled:opacity-50 ${
            course ? "text-[var(--foreground)]" : "text-[var(--muted-foreground)]"
          } ${className}`}
        >
          <BookMarked className="h-3.5 w-3.5 shrink-0" aria-hidden />
          <span className="min-w-0 truncate">{label}</span>
          <ChevronDown className="h-3 w-3 shrink-0 opacity-60" aria-hidden />
        </button>
      </Tooltip>
      {sessionId ? (
        <CoursePickerDialog
          open={open}
          sessionId={sessionId}
          bindingState={state}
          currentCourseId={course?.course_id}
          disabled={disabled}
          onClose={() => setOpen(false)}
        />
      ) : null}
    </>
  );
}
