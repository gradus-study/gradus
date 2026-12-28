// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useId, useLayoutEffect, useState, useSyncExternalStore } from "react";
import { BookMarked, Check, ChevronDown, Loader2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { isCourseApiError, putCourseBinding, unbindCourse, type Course } from "@/lib/course-api";
import Tooltip from "@/shared/ui/Tooltip";
import { bindingModeFor } from "@/lib/course-binding";

import { useTmMenu } from "../composer/useTmMenu";
import { chipCourse, courseChoices, useCourseChip } from "./course-choices";

/** Upper bound for the menu's width; the viewport margin keeps it on screen. */
const MENU_WIDTH = 260;
const MENU_MARGIN = 16;
const SMALL_SCREEN_QUERY = "(max-width: 639.98px)";

function useBelowSm(): boolean {
  return useSyncExternalStore(
    (onStoreChange) => {
      if (typeof window === "undefined" || !window.matchMedia) return () => {};
      const query = window.matchMedia(SMALL_SCREEN_QUERY);
      query.addEventListener("change", onStoreChange);
      return () => query.removeEventListener("change", onStoreChange);
    },
    () => typeof window !== "undefined" && window.matchMedia(SMALL_SCREEN_QUERY).matches,
    () => false,
  );
}

export interface CourseChipProps {
  /** The conversation on the server (the route's); null before its first message. */
  sessionId: string | null;
  /** The course path the page is on, for a conversation not created yet. */
  pathId?: string | null;
  /** A turn is running or the page is between conversations: no changes now. */
  disabled?: boolean;
  /** Re-read the binding when this changes (a turn ended). */
  refreshKey?: string;
  /** A new, unsent conversation: start it in this course (learning mode). */
  onStartInCourse?: (course: Course) => void;
  /**
   * A new, unsent conversation that already has its course (opened from the
   * course): choosing that course again takes it back out.
   */
  onClearNew?: () => void;
  /** After the conversation was filed under this course. */
  onBound?: (course: Course) => void;
  /** After the conversation left its course. */
  onRemoved?: (sessionId: string) => void;
}

/**
 * The course chip in the chat header. It names the
 * conversation's course — as its binding says — or offers to choose one.
 * Choosing files the conversation under that course (`resolve` for an open
 * choice, with the open proposal when there is one; `correct` for a bound
 * conversation); a new conversation starts in the course instead, in learning
 * mode. The page acts on either in place. A bound
 * conversation can be removed from its course; its recorded learning
 * stays. Not shown where there is nothing to choose. A course archived since
 * is marked so; the conversation goes on in it.
 */
export function CourseChip({
  sessionId,
  pathId = null,
  disabled = false,
  refreshKey = "",
  onStartInCourse,
  onClearNew,
  onBound,
  onRemoved,
}: CourseChipProps) {
  const { t } = useTranslation();
  const belowSm = useBelowSm();
  const { courses, view, loaded, refresh } = useCourseChip(true, sessionId, refreshKey);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Fixed to the viewport and kept inside it: the chip can sit anywhere along
  // the header, and on a phone a menu hung from it would run off the edge.
  const [position, setPosition] = useState<{ top: number; left: number; width: number } | null>(null);
  const { rootRef, menuRef } = useTmMenu<HTMLDivElement>(open, setOpen, { ready: position !== null });
  const menuId = useId();

  useLayoutEffect(() => {
    if (!open) {
      setPosition(null);
      return;
    }
    const place = () => {
      const trigger = rootRef.current?.querySelector<HTMLElement>('[aria-haspopup="menu"]');
      if (!trigger) return;
      const rect = trigger.getBoundingClientRect();
      const width = Math.min(MENU_WIDTH, window.innerWidth - 2 * MENU_MARGIN);
      const left = Math.max(MENU_MARGIN, Math.min(rect.left, window.innerWidth - width - MENU_MARGIN));
      setPosition({ top: rect.bottom + 4, left, width });
    };
    place();
    window.addEventListener("resize", place);
    return () => window.removeEventListener("resize", place);
  }, [open, rootRef]);

  const { state, course: current, proposalId } = chipCourse({ view, courses, sessionId, pathId });
  const choices = courseChoices(courses);
  // A course the conversation is in stays listed (and checked) even while planning.
  const listed: Course[] =
    current && !choices.some((course) => course.course_id === current.course_id) ? [current, ...choices] : choices;
  if (!loaded || (!current && choices.length === 0)) return null;

  const isNew = !sessionId;
  const failure = (reason: unknown) =>
    isCourseApiError(reason) && reason.code === "turn_running"
      ? t("The tutor is still answering. Try again when the turn ends.")
      : t("shell.course.changeFailed");

  const choose = async (course: Course) => {
    if (busy || disabled) return;
    const isCurrent = course.course_id === current?.course_id;
    if (isNew) {
      setOpen(false);
      if (isCurrent) onClearNew?.();
      else onStartInCourse?.(course);
      return;
    }
    if (isCurrent) {
      setOpen(false);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await putCourseBinding(sessionId, {
        course_id: course.course_id,
        mode: bindingModeFor(state),
        ...(proposalId ? { proposal_id: proposalId } : {}),
      });
      setOpen(false);
      onBound?.(course);
    } catch (reason) {
      setError(failure(reason));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (busy || disabled || !sessionId || state !== "bound") return;
    setBusy(true);
    setError(null);
    try {
      const result = await unbindCourse(sessionId);
      if (!result.unbound) {
        // Already out of the course (removed elsewhere): nothing moved.
        setError(t("shell.course.notInCourse"));
        refresh();
        return;
      }
      setOpen(false);
      onRemoved?.(sessionId);
    } catch (reason) {
      setError(failure(reason));
    } finally {
      setBusy(false);
    }
  };

  const label = current ? current.canonical_name : t("shell.course.choose");
  // A conversation in an archived course still continues; the chip says the course is archived.
  const archived = current?.status === "archived";
  const accessibleLabel = current
    ? archived
      ? t("shell.course.chipLabelArchived", { name: current.canonical_name })
      : t("shell.course.chipLabel", { name: current.canonical_name })
    : t("shell.course.choose");

  const trigger = (
    <button
      type="button"
      className="tm-course-chip"
      data-course-entry
      data-empty={current ? undefined : ""}
      aria-haspopup="menu"
      aria-expanded={open}
      aria-controls={open ? menuId : undefined}
      aria-label={accessibleLabel}
      disabled={disabled}
      onClick={() => {
        setError(null);
        setOpen((value) => !value);
      }}
    >
      {belowSm ? <BookMarked size={14} strokeWidth={1.8} aria-hidden /> : null}
      {!belowSm ? <span className="tm-course-chip-name">{label}</span> : null}
      {!belowSm && archived ? (
        <span className="tm-course-chip-state" aria-hidden>
          {t("shell.archived")}
        </span>
      ) : null}
      {!belowSm ? <ChevronDown size={14} strokeWidth={1.8} aria-hidden /> : null}
    </button>
  );

  return (
    <div ref={rootRef} className="tm-course-chip-root">
      {belowSm ? (
        <Tooltip label={accessibleLabel} side="bottom">
          {trigger}
        </Tooltip>
      ) : trigger}
      {open && (
        <div
          className="dt-popover tm-course-menu"
          style={position ? { top: position.top, left: position.left, width: position.width } : { visibility: "hidden" }}
        >
          <div ref={menuRef} id={menuId} role="menu" aria-label={t("shell.course.choose")} aria-busy={busy || undefined}>
            {listed.map((course) => {
              const checked = course.course_id === current?.course_id;
              return (
                <button
                  key={course.course_id}
                  type="button"
                  role="menuitemradio"
                  aria-checked={checked}
                  aria-disabled={busy || undefined}
                  className="dt-menu-item"
                  onClick={() => void choose(course)}
                >
                  <span className="min-w-0 flex-1 truncate">{course.canonical_name}</span>
                  {checked ? <Check size={15} strokeWidth={2} aria-hidden /> : null}
                </button>
              );
            })}
            {state === "bound" && !isNew ? (
              <>
                <div role="separator" className="dt-menu-divider" />
                <button
                  type="button"
                  role="menuitem"
                  aria-disabled={busy || undefined}
                  className="dt-menu-item"
                  onClick={() => void remove()}
                >
                  <span className="flex-1">{t("shell.course.remove")}</span>
                </button>
              </>
            ) : null}
          </div>
          {/* Outside the menu: a menu holds only its items. */}
          {busy ? (
            <div className="tm-menu-status" role="status">
              <Loader2 size={14} className="animate-spin" aria-hidden />
              <span>{t("shell.course.saving")}</span>
            </div>
          ) : null}
          {error ? (
            <p className="tm-menu-error" role="alert">
              {error}
            </p>
          ) : null}
        </div>
      )}
    </div>
  );
}
