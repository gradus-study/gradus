// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type CSSProperties, type RefObject } from "react";
import { createPortal } from "react-dom";
import { Archive, Layers, MoreHorizontal, Pencil } from "lucide-react";
import { useTranslation } from "react-i18next";

import { courseErrorMessage } from "@/components/chat/home/CourseCreateForm";
import { CourseApiError, archiveCourse, listCourses, renameCourse, type Course } from "@/lib/course-api";
import { courseDetailRoute } from "@/lib/learning-routes";
import { notify } from "@/lib/notifications";
import { Button, Dialog } from "@/shared/ui";
import { useMenuPopover } from "@/shared/ui/useMenuPopover";

const MENU_WIDTH = 188;
const MENU_HEIGHT = 140;

/**
 * A course's "⋯": its page (from the sidebar), rename, and
 * archive. Archiving is undone from Account › Archived, so it asks nothing.
 * "Adjust learning plan" waits for the backend's plan revision.
 */
export function CourseMenu({
  course,
  withDetail = false,
  withRename = true,
  className = "tm-icon-button",
  onNavigate,
  onArchived,
}: {
  /** Without `revision` (the sidebar's course map has none), renaming reads it first. */
  course: Pick<Course, "course_id" | "canonical_name"> & { revision?: number };
  /** Offer the course's page (where the menu is not on it). */
  withDetail?: boolean;
  /** A course still being planned takes its name from the draft card, so it offers only archive. */
  withRename?: boolean;
  className?: string;
  /** After following the page link (the phone drawer closes). */
  onNavigate?: () => void;
  onArchived?: () => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [position, setPosition] = useState<CSSProperties>({});
  const rootRef = useMenuPopover<HTMLDivElement>(open, setOpen);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const name = course.canonical_name;

  // Fixed to the viewport: any scroll or resize closes it rather than leave it behind.
  useEffect(() => {
    if (!open) return;
    const close = () => setOpen(false);
    window.addEventListener("scroll", close, true);
    window.addEventListener("resize", close);
    return () => {
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
    };
  }, [open]);

  const toggle = () => {
    const rect = triggerRef.current?.getBoundingClientRect();
    if (rect) {
      const below = rect.bottom + 4 + MENU_HEIGHT < window.innerHeight;
      setPosition({
        left: Math.max(8, Math.min(rect.right - MENU_WIDTH, window.innerWidth - MENU_WIDTH - 8)),
        ...(below
          ? { top: rect.bottom + 4, bottom: "auto" }
          : { top: "auto", bottom: window.innerHeight - rect.top + 4 }),
      });
    }
    setOpen((value) => !value);
  };

  const archive = async () => {
    setOpen(false);
    try {
      await archiveCourse(course.course_id);
      notify(t("shell.course.archivedNotice", { name }), { tone: "success" });
      onArchived?.();
    } catch (error) {
      notify(courseErrorMessage(t, error), { tone: "error" });
    }
  };

  return (
    <div ref={rootRef} className="tm-course-menu-root" data-menu-open={open || undefined}>
      <button
        ref={triggerRef}
        type="button"
        className={className}
        aria-label={t("shell.course.options", { name })}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={(event) => {
          event.stopPropagation();
          toggle();
        }}
      >
        <MoreHorizontal size={16} strokeWidth={1.8} aria-hidden />
      </button>
      {open && (
        <div role="menu" aria-label={name} className="dt-popover tm-course-options" style={position}>
          {withDetail && (
            <Link
              role="menuitem"
              href={courseDetailRoute(course.course_id)}
              prefetch={false}
              className="dt-menu-item"
              onClick={() => {
                setOpen(false);
                onNavigate?.();
              }}
            >
              <Layers size={15} strokeWidth={1.6} aria-hidden />
              <span>{t("shell.course.detail")}</span>
            </Link>
          )}
          {withRename && (
            <>
              <button
                type="button"
                role="menuitem"
                className="dt-menu-item"
                onClick={() => {
                  setOpen(false);
                  setRenaming(true);
                }}
              >
                <Pencil size={15} strokeWidth={1.6} aria-hidden />
                <span>{t("shell.rename")}</span>
              </button>
            </>
          )}
          {(withDetail || withRename) && <div className="dt-menu-divider" />}
          <button type="button" role="menuitem" className="dt-menu-item" onClick={() => void archive()}>
            <Archive size={15} strokeWidth={1.6} aria-hidden />
            <span>{t("shell.course.archive")}</span>
          </button>
        </div>
      )}
      {/* On the page body: the sidebar (a drawer on phones) must not clip or capture it. */}
      {renaming &&
        createPortal(
          <RenameCourseDialog
            course={course}
            open
            onClose={() => setRenaming(false)}
            returnFocusRef={triggerRef}
          />,
          document.body,
        )}
    </div>
  );
}

function RenameCourseDialog({
  course,
  open,
  onClose,
  returnFocusRef,
}: {
  course: Pick<Course, "course_id" | "canonical_name"> & { revision?: number };
  open: boolean;
  onClose: () => void;
  returnFocusRef?: RefObject<HTMLElement | null>;
}) {
  const { t } = useTranslation();
  const [name, setName] = useState(course.canonical_name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setName(course.canonical_name);
    setError(null);
  }, [open, course.canonical_name]);

  const trimmed = name.trim();
  const changed = Boolean(trimmed) && trimmed !== course.canonical_name;

  const submit = async () => {
    if (!changed || busy) return;
    setBusy(true);
    setError(null);
    try {
      const revision =
        course.revision ??
        (await listCourses({ status: "active" })).courses.find((item) => item.course_id === course.course_id)?.revision;
      if (revision === undefined) throw new CourseApiError("course_not_found", 404, "");
      await renameCourse(course.course_id, revision, trimmed);
      onClose();
    } catch (reason) {
      setError(courseErrorMessage(t, reason));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      title={t("shell.course.renameTitle")}
      onClose={onClose}
      size="sm"
      busy={busy}
      closeLabel={t("shell.ref.close")}
      returnFocusRef={returnFocusRef}
      // A changed name is not dropped by a stray click outside (docs/design-guidelines.md).
      closeOnBackdrop={!changed}
      closeOnEscape={!changed}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={busy}>
            {t("Cancel")}
          </Button>
          <Button onClick={() => void submit()} disabled={!changed || busy}>
            {t("Save")}
          </Button>
        </>
      }
    >
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
      >
        <input
          data-autofocus
          className="tm-reply-input tm-notebooks-input"
          value={name}
          maxLength={80}
          onChange={(event) => setName(event.target.value)}
          aria-label={t("shell.course.name")}
          autoComplete="off"
        />
        {error ? (
          <p className="tm-menu-error" role="alert">
            {error}
          </p>
        ) : null}
      </form>
    </Dialog>
  );
}
