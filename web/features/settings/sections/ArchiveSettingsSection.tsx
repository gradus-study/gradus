// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useMemo, useState } from "react";
import { Loader2, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import { SettingsPageHeader, inputClass } from "@/components/settings/shared";
import { OutlineButton } from "@/components/settings/OutlineButton";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import {
  ArchivedConversationRow,
  ArchivedCourseRow,
} from "@/components/space/ArchiveRows";
import type { SessionSummary } from "@/lib/session-api";
import { displaySessionTitle } from "@/lib/session-title";
import type { ArchivedConversation } from "@/lib/session-archive";
import { timeMs } from "@/features/ui-layout/tm/learning/my-learning";
import { useArchiveData, type ArchiveCourseGroup } from "./use-archive-data";

type ArchiveFilter = "all" | "chats" | "courses";

type ArchiveItem =
  | { kind: "chat"; time: number; row: ArchivedConversation }
  | { kind: "course"; time: number; group: ArchiveCourseGroup };

const chatMatches = (
  row: ArchivedConversation,
  needle: string,
  fallbackTitle: string,
) =>
  !needle ||
  displaySessionTitle(row.session.title, fallbackTitle)
    .toLowerCase()
    .includes(needle);

/**
 * The archive: ONE mixed list of archived
 * chats and courses, newest first, with a segmented type filter, one search
 * over both types, and the bulk clean toolbar. Courses are never deletable:
 * their rows have no checkbox, so select-all and bulk
 * delete only ever touch chats.
 */
export default function ArchiveSettingsSection() {
  const { t } = useTranslation();
  const {
    courses,
    loading,
    error,
    busy,
    conversations,
    courseGroups,
    refresh,
    mutate,
    open,
    remove,
    removeMany,
    restoreConversation,
    restoreCourse,
  } = useArchiveData();
  const [pendingDelete, setPendingDelete] = useState<SessionSummary | null>(null);
  const [filter, setFilter] = useState<ArchiveFilter>("all");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [bulkConfirmOpen, setBulkConfirmOpen] = useState(false);
  const [bulkError, setBulkError] = useState("");

  const filteredConversations = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return conversations.filter((row) => chatMatches(row, needle, t("New chat")));
  }, [conversations, query, t]);

  const filteredCourseGroups = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return courseGroups;
    return courseGroups.filter((group) =>
      group.course.canonical_name.toLowerCase().includes(needle),
    );
  }, [courseGroups, query]);

  // Neither type records an archived-at timestamp; the last-updated time
  // stands in for it, and the mixed list sorts on it, newest first.
  const items = useMemo<ArchiveItem[]>(() => {
    const chats: ArchiveItem[] = filteredConversations.map((row) => ({
      kind: "chat",
      time: timeMs(row.session.updated_at),
      row,
    }));
    const courseItems: ArchiveItem[] = filteredCourseGroups.map((group) => ({
      kind: "course",
      time: timeMs(group.course.updated_at),
      group,
    }));
    const mixed =
      filter === "chats"
        ? chats
        : filter === "courses"
          ? courseItems
          : [...chats, ...courseItems];
    return mixed.sort((a, b) => b.time - a.time);
  }, [filter, filteredConversations, filteredCourseGroups]);

  // The course a chat belongs to, for its subtitle (from the session map the
  // archive already loads with the courses).
  const courseNameBySession = useMemo(() => {
    const names = new Map(
      (courses?.map.courses ?? []).map((course) => [course.course_id, course.name]),
    );
    const bySession = new Map<string, string>();
    for (const [sessionId, entry] of Object.entries(courses?.map.sessions ?? {})) {
      const name = names.get(entry.course_id);
      if (name) bySession.set(sessionId, name);
    }
    return bySession;
  }, [courses]);

  const visibleIds = useMemo(
    () =>
      items.flatMap((item) =>
        item.kind === "chat" ? [item.row.session.session_id] : [],
      ),
    [items],
  );

  // The bulk action only ever touches what the user can see: the selection
  // intersected with the currently visible rows. Rows
  // hidden by the search or the type filter drop out silently.
  const selectedIds = useMemo(() => {
    const visible = new Set(visibleIds);
    return [...selected].filter((id) => visible.has(id));
  }, [selected, visibleIds]);

  const selectedVisibleCount = visibleIds.filter((id) =>
    selected.has(id),
  ).length;
  const allVisibleSelected =
    visibleIds.length > 0 && selectedVisibleCount === visibleIds.length;

  // Changing the query or the type filter prunes selections the new view
  // hides, so a confirmed bulk delete can never remove a chat the user
  // cannot see.
  const pruneSelection = (nextQuery: string, nextFilter: ArchiveFilter) => {
    setSelected((current) => {
      if (nextFilter === "courses") return current.size ? new Set() : current;
      const needle = nextQuery.trim().toLowerCase();
      if (!needle) return current;
      const stillVisible = new Set(
        conversations
          .filter((row) => chatMatches(row, needle, t("New chat")))
          .map((row) => row.session.session_id),
      );
      const pruned = new Set([...current].filter((id) => stillVisible.has(id)));
      return pruned.size === current.size ? current : pruned;
    });
  };

  const changeQuery = (next: string) => {
    setQuery(next);
    pruneSelection(next, filter);
  };

  const changeFilter = (next: ArchiveFilter) => {
    setFilter(next);
    pruneSelection(query, next);
  };

  const toggleSelect = (id: string) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleSelectAllVisible = () => {
    setSelected((current) => {
      const next = new Set(current);
      if (allVisibleSelected) visibleIds.forEach((id) => next.delete(id));
      else visibleIds.forEach((id) => next.add(id));
      return next;
    });
  };

  const runBulkDelete = async () => {
    const outcome = await removeMany(selectedIds);
    // Another operation is already running: keep the dialog and selection.
    if (!outcome) return;
    setBulkConfirmOpen(false);
    setSelected(new Set());
    setBulkError(
      outcome.failed.length
        ? t(
            "{{count}} of the selected chats could not be deleted and remain in the list.",
            { count: outcome.failed.length },
          )
        : "",
    );
  };

  const segments: { key: ArchiveFilter; label: string; count: number }[] = [
    {
      key: "all",
      label: t("All"),
      count: conversations.length + courseGroups.length,
    },
    {
      key: "chats",
      label: t("settings.archive.filterChats"),
      count: conversations.length,
    },
    { key: "courses", label: t("Courses"), count: courseGroups.length },
  ];

  const hasContent = conversations.length + courseGroups.length > 0;
  const emptyText =
    query.trim() && hasContent
      ? t("No archived chats match your search.")
      : filter === "chats"
        ? t("No archived chats.")
        : filter === "courses"
          ? t("No archived courses.")
          : t("No archived content.");

  return (
    <div data-settings-page="archive">
      <SettingsPageHeader title={t("Settings tab archive")} />

      {error && (
        <p role="alert" className="mb-4 text-sm text-[var(--destructive)]">
          {error}
        </p>
      )}
      {bulkError && (
        <p role="alert" className="mb-4 text-sm text-[var(--destructive)]">
          {bulkError}
        </p>
      )}

      {loading ? (
        <div
          role="status"
          className="flex items-center gap-2 py-8 text-sm text-[var(--muted-foreground)]"
        >
          <Loader2 size={16} className="animate-spin" aria-hidden />
          {t("Loading...")}
        </div>
      ) : (
        <>
          {courses?.failed && (
            <p role="alert" className="py-3 text-sm text-[var(--destructive)]">
              {t("shell.archive.coursesFailed")}{" "}
              <button
                type="button"
                onClick={() => void refresh()}
                className="underline underline-offset-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
              >
                {t("Retry")}
              </button>
            </p>
          )}

          {hasContent && (
            <div className="mb-3 flex flex-wrap items-center gap-3">
              {/* On narrow phones the segmented filter takes its own line so
                  the toolbar wraps without horizontal overflow. */}
              <div
                role="group"
                aria-label={t("Filter archived content")}
                className="flex shrink-0 items-center gap-0.5 rounded-lg border border-[var(--border)] p-0.5 max-sm:basis-full"
              >
                {segments.map((segment) => (
                  <button
                    key={segment.key}
                    type="button"
                    aria-pressed={filter === segment.key}
                    onClick={() => changeFilter(segment.key)}
                    className={`flex-1 rounded-md px-2.5 py-1 text-xs font-medium transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)] sm:flex-none ${
                      filter === segment.key
                        ? "bg-[var(--accent)] text-[var(--foreground)]"
                        : "text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
                    }`}
                  >
                    {segment.label}{" "}
                    <span className="font-normal text-[var(--muted-foreground)]">
                      {segment.count}
                    </span>
                  </button>
                ))}
              </div>
              <input
                type="search"
                value={query}
                onChange={(event) => changeQuery(event.target.value)}
                aria-label={t("Search archived chats")}
                placeholder={t("Search archived chats")}
                className={`${inputClass} min-w-0 flex-1 sm:max-w-xs`}
              />
              <label className="flex shrink-0 cursor-pointer items-center gap-2 text-xs text-[var(--muted-foreground)]">
                <input
                  type="checkbox"
                  checked={allVisibleSelected}
                  ref={(node) => {
                    if (node) {
                      node.indeterminate =
                        selectedVisibleCount > 0 && !allVisibleSelected;
                    }
                  }}
                  onChange={toggleSelectAllVisible}
                  disabled={visibleIds.length === 0 || Boolean(busy)}
                  className="h-4 w-4 cursor-pointer accent-[var(--foreground)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)] disabled:cursor-not-allowed disabled:opacity-50"
                />
                {t("Select all")}
              </label>
              {selectedIds.length > 0 && (
                <span className="shrink-0 text-xs text-[var(--muted-foreground)]">
                  {t("{{count}} selected", { count: selectedIds.length })}
                </span>
              )}
              <OutlineButton
                icon={
                  <Trash2
                    size={13}
                    strokeWidth={1.8}
                    className="text-[var(--destructive)]"
                    aria-hidden
                  />
                }
                disabled={selectedIds.length === 0 || Boolean(busy)}
                onClick={() => {
                  setBulkError("");
                  setBulkConfirmOpen(true);
                }}
              >
                {t("Delete selected")}
              </OutlineButton>
            </div>
          )}

          {items.length === 0 ? (
            <p className="py-4 text-sm text-[var(--muted-foreground)]">
              {emptyText}
            </p>
          ) : (
            <div>
              {items.map((item) =>
                item.kind === "chat" ? (
                  <ArchivedConversationRow
                    key={item.row.session.session_id}
                    row={item.row}
                    courseName={courseNameBySession.get(item.row.session.session_id)}
                    restoring={busy === `restore:${item.row.session.session_id}`}
                    deleting={busy === `delete:${item.row.session.session_id}`}
                    disabled={Boolean(busy)}
                    onOpen={open}
                    onRestore={(id) => void restoreConversation(id)}
                    onDelete={(id) =>
                      setPendingDelete(
                        conversations.find(
                          (entry) => entry.session.session_id === id,
                        )?.session ?? null,
                      )
                    }
                    selected={selected.has(item.row.session.session_id)}
                    onToggleSelect={toggleSelect}
                    demo
                  />
                ) : (
                  <ArchivedCourseRow
                    key={item.group.course.course_id}
                    course={item.group.course}
                    conversationCount={item.group.sessions.length}
                    restoring={busy === `course:${item.group.course.course_id}`}
                    disabled={Boolean(busy)}
                    onRestore={(target) => void restoreCourse(target)}
                    demo
                  />
                ),
              )}
            </div>
          )}
        </>
      )}

      <ConfirmDialog
        open={pendingDelete !== null}
        title={t("Delete permanently")}
        confirmLabel={t("Delete permanently")}
        tone="danger"
        onConfirm={() => {
          if (!pendingDelete) return;
          const id = pendingDelete.session_id;
          setPendingDelete(null);
          void mutate(`delete:${id}`, () => remove(id));
        }}
        onCancel={() => setPendingDelete(null)}
      >
        {t(
          "Permanently delete this chat and its tutor threads? This cannot be undone.",
        )}
      </ConfirmDialog>

      <ConfirmDialog
        open={bulkConfirmOpen}
        title={t("Delete selected chats")}
        confirmLabel={t("Delete selected")}
        tone="danger"
        busy={busy === "bulk"}
        onConfirm={() => void runBulkDelete()}
        onCancel={() => setBulkConfirmOpen(false)}
      >
        {t(
          "Permanently delete the selected chats ({{count}})? This cannot be undone.",
          { count: selectedIds.length },
        )}
      </ConfirmDialog>
    </div>
  );
}
