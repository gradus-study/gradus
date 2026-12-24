"use client";
// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/space/ArchivedConversations.tsx.

import {
  ArchiveRestore,
  Folder,
  Loader2,
  MessagesSquare,
  Trash2,
} from "lucide-react";
import { useTranslation } from "react-i18next";

import Tooltip from "@/shared/ui/Tooltip";
import {
  DeleteIconButton,
  OutlineButton,
} from "@/components/settings/OutlineButton";
import { useDisciplineLabel } from "@/hooks/useAcademicMetadata";
import { AcademicMetadataRetry } from "@/components/AcademicMetadataRetry";
import type { Course } from "@/lib/course-api";
import { formatRelativeTime } from "@/lib/relative-time";
import { timeMs } from "@/features/ui-layout/tm/learning/my-learning";
import type { ArchivedConversation } from "@/lib/session-archive";
import {
  displaySessionTitle,
  isPlaceholderSessionTitle,
} from "@/lib/session-title";

/**
 * One row renderer for the archive, shared by the admin archive page and the
 * User Archive tab. `demo` selects the settings
 * look — leading glyph, token type sizes, "Restore", a titled delete label and
 * visible focus rings; the default reproduces the upstream admin row exactly
 * so that page keeps its current appearance and behaviour.
 */
export interface ArchivedConversationRowProps {
  row: ArchivedConversation;
  restoring?: boolean;
  deleting?: boolean;
  disabled?: boolean;
  onOpen: (sessionId: string) => void;
  onRestore: (sessionId: string) => void;
  onDelete?: (sessionId: string) => void;
  /** Demo branch only: bulk-select checkbox. */
  selected?: boolean;
  onToggleSelect?: (sessionId: string) => void;
  /** Demo branch only: the course this chat belongs to, for the subtitle. */
  courseName?: string;
  demo?: boolean;
}

export function ArchivedConversationRow({
  row,
  restoring = false,
  deleting = false,
  disabled = false,
  onOpen,
  onRestore,
  onDelete,
  selected = false,
  onToggleSelect,
  courseName,
  demo = false,
}: ArchivedConversationRowProps) {
  const { t, i18n } = useTranslation();
  const { session, container } = row;
  const title = displaySessionTitle(session.title, t("New chat"));
  // The Demo subtitle names the course when the chat belongs to one; the
  // upstream row keeps its topic/collection container.
  const meta = [
    demo ? courseName || container : container,
    formatRelativeTime(session.updated_at, i18n.language),
  ]
    .filter(Boolean)
    .join(" · ");

  if (demo) {
    return (
      <div className="flex min-w-0 items-center gap-3 border-b border-[color-mix(in_srgb,var(--border)_55%,transparent)] py-3">
        {onToggleSelect && (
          <input
            type="checkbox"
            checked={selected}
            onChange={() => onToggleSelect(session.session_id)}
            disabled={disabled}
            aria-label={t("Select {{title}}", { title })}
            className="h-4 w-4 shrink-0 cursor-pointer accent-[var(--foreground)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)] disabled:cursor-not-allowed disabled:opacity-50"
          />
        )}
        <MessagesSquare
          size={17}
          strokeWidth={1.7}
          className="shrink-0 text-[var(--muted-foreground)]"
          aria-hidden
        />
        <button
          type="button"
          onClick={() => onOpen(session.session_id)}
          className="min-w-0 flex-1 text-left focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
        >
          <span className="block truncate text-sm font-medium text-[var(--foreground)]">
            {title}
          </span>
          <span className="mt-0.5 block truncate text-xs text-[var(--muted-foreground)]">
            {meta}
          </span>
        </button>
        <OutlineButton
          size="sm"
          busy={restoring}
          disabled={disabled}
          onClick={() => onRestore(session.session_id)}
          icon={<ArchiveRestore size={13} strokeWidth={1.8} aria-hidden />}
        >
          {t("Restore")}
        </OutlineButton>
        {onDelete && (
          <DeleteIconButton
            busy={deleting}
            disabled={disabled}
            label={t("Delete {{title}} permanently", { title })}
            onClick={() => onDelete(session.session_id)}
          />
        )}
      </div>
    );
  }

  return (
    <div className="flex items-center justify-between gap-4 border-t border-[var(--border)]/50 py-2.5 first:border-t-0">
      <button
        type="button"
        disabled={disabled}
        onClick={() => onOpen(session.session_id)}
        className="min-w-0 flex-1 px-1 text-left"
      >
        <div
          className={`truncate text-[13px] font-medium text-[var(--foreground)] ${
            isPlaceholderSessionTitle(session.title) ? "italic" : ""
          }`}
        >
          {title}
        </div>
        <p className="mt-0.5 truncate text-[11.5px] text-[var(--muted-foreground)]">
          {meta}
        </p>
      </button>
      {onDelete && (
        <Tooltip label={t("Delete permanently")} side="top">
          <button
            type="button"
            onClick={() => onDelete(session.session_id)}
            disabled={disabled || restoring || deleting}
            aria-label={t("Delete permanently")}
            className="shrink-0 rounded-lg p-2 text-[var(--muted-foreground)] hover:bg-red-500/10 hover:text-red-600 disabled:opacity-50"
          >
            {deleting ? (
              <Loader2 size={15} className="animate-spin" />
            ) : (
              <Trash2 size={15} />
            )}
          </button>
        </Tooltip>
      )}
      <button
        type="button"
        onClick={() => onRestore(session.session_id)}
        disabled={disabled || restoring}
        className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-[var(--border)] px-2.5 py-1.5 text-[12px] font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--muted)] disabled:opacity-50"
      >
        {restoring ? (
          <Loader2 size={13} className="animate-spin" />
        ) : (
          <ArchiveRestore size={13} strokeWidth={1.8} />
        )}
        {t("Unarchive")}
      </button>
    </div>
  );
}

export interface ArchivedCourseRowProps {
  course: Course;
  conversationCount: number;
  restoring?: boolean;
  disabled?: boolean;
  onRestore: (course: Course) => void;
  demo?: boolean;
}

export function ArchivedCourseRow({
  course,
  conversationCount,
  restoring = false,
  disabled = false,
  onRestore,
  demo = false,
}: ArchivedCourseRowProps) {
  const { t, i18n } = useTranslation();
  const disciplineLabel = useDisciplineLabel();
  const meta = [
    disciplineLabel(course.discipline),
    t("shell.archive.conversationCount", { count: conversationCount }),
    ...(demo
      ? [formatRelativeTime(timeMs(course.updated_at) / 1000, i18n.language)]
      : []),
  ].join(" · ");

  if (demo) {
    return (
      <div className="flex min-w-0 items-center gap-3 border-b border-[color-mix(in_srgb,var(--border)_55%,transparent)] py-3">
        {/* Courses are never deletable: no checkbox at
            all, so select-all only ever covers chats. */}
        <Folder
          size={18}
          strokeWidth={1.7}
          className="shrink-0 text-[var(--muted-foreground)]"
          aria-hidden
        />
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-medium text-[var(--foreground)]">
            {course.canonical_name}
          </div>
          <p className="mt-0.5 truncate text-xs text-[var(--muted-foreground)]">
            {meta}
          </p>
          <AcademicMetadataRetry />
        </div>
        <OutlineButton
          size="sm"
          busy={restoring}
          disabled={disabled}
          onClick={() => onRestore(course)}
          icon={<ArchiveRestore size={13} strokeWidth={1.8} aria-hidden />}
        >
          {t("shell.archive.restoreCourse")}
        </OutlineButton>
      </div>
    );
  }

  return (
    <div className="flex items-center gap-3 py-2.5">
      <div className="min-w-0 flex-1 px-1">
        <div className="truncate text-[13px] font-semibold text-[var(--foreground)]">
          {course.canonical_name}
        </div>
        <p className="mt-0.5 truncate text-[11.5px] text-[var(--muted-foreground)]">
          {meta}
        </p>
        <AcademicMetadataRetry />
      </div>
      <button
        type="button"
        onClick={() => onRestore(course)}
        disabled={disabled || restoring}
        className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-[var(--border)] px-2.5 py-1.5 text-[12px] font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--muted)] disabled:opacity-50"
      >
        {restoring ? (
          <Loader2 size={13} className="animate-spin" aria-hidden />
        ) : (
          <ArchiveRestore size={13} strokeWidth={1.8} aria-hidden />
        )}
        {t("shell.archive.restoreCourse")}
      </button>
    </div>
  );
}
