// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import dynamic from "next/dynamic";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { ChevronDown, ChevronRight, PanelLeftClose, PanelLeftOpen, Plus, Search, SquarePen, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useSidebarDrawer } from "@/components/layout/AppShell";
import { useCoursePlanningHandoff } from "@/components/space/learning/useCourseCreation";
import { useAppShell } from "@/context/AppShellContext";
import { useAuthStatus } from "@/hooks/useAuthStatus";
import { useDevice } from "@/hooks/useDevice";
import { COURSE_SESSION_CHANGED_EVENT } from "@/lib/course-api";
import { EMPTY_COURSE_MAP, fetchCourseMap, type CourseMap } from "@/lib/course-map-api";
import { chatSessionRoute, courseDetailRoute } from "@/lib/learning-routes";
import { SHORTCUTS, matchesShortcut } from "@/lib/shortcuts";
import { handleShortcutHelpKey } from "@/lib/shortcut-help";
import Tooltip from "@/shared/ui/Tooltip";
import { navigateTask } from "@/lib/workspace-scope";
import type { SessionSummary } from "@/lib/session-api";
import type { SidebarShellProps } from "../types";
import { AccountMenu } from "./AccountMenu";
import {
  ConversationRow,
  type ConversationActions,
  type ConversationTreeItem,
} from "./ConversationRow";
import { CourseMenu } from "./learning/CourseMenu";
import { TmNewCourseDialog } from "./learning/TmNewCourseDialog";
import { useCourseActions } from "./learning/useCourseData";
import { buildConversationTree, latestOutlineSession, type CourseFolder, type DayBucket } from "./conversation-tree";
import { MAIN_ENTRIES, isEntryActive } from "./shell-entries";
import { useSidebarTreeNavigation, type SidebarTreeNode } from "./useSidebarTreeNavigation";
import { Wordmark } from "@/components/layout/Wordmark";

// Loaded on first Ctrl/⌘ K, with the indexes it searches.
const CommandPalette = dynamic(
  () => import("@/components/sidebar/CommandPalette").then((module) => module.CommandPalette),
  { ssr: false },
);

const RECENT_PAGE = 40;

const BUCKET_LABELS: Record<DayBucket, string> = {
  today: "shell.today",
  yesterday: "shell.yesterday",
  week: "shell.last7Days",
  month: "shell.last30Days",
  earlier: "shell.earlier",
};

type CourseMapState = { map: CourseMap; failed: boolean };

/** How long the list must hold still before the course map is read again. */
const COURSE_MAP_DEBOUNCE_MS = 400;

/**
 * The course of every conversation, refreshed when the list changes.
 * Off (an empty map, no request) when the shell lists no conversations.
 */
export function useCourseMap(sessions: readonly SessionSummary[], enabled: boolean) {
  const [state, setState] = useState<CourseMapState>({ map: EMPTY_COURSE_MAP, failed: false });
  const [attempt, setAttempt] = useState(0);
  // A turn that files a conversation under a course ends with the list's
  // newest time moving, so that is what triggers a refresh.
  const newest = sessions.reduce((max, session) => Math.max(max, session.updated_at || 0), 0);
  const signature = `${sessions.length}:${newest}`;
  const loaded = useRef(false);
  // Choosing or removing a conversation's course does not move the list, so
  // the request that did it says so (`COURSE_SESSION_CHANGED_EVENT`).
  useEffect(() => {
    if (!enabled) return;
    const bump = () => setAttempt((value) => value + 1);
    window.addEventListener(COURSE_SESSION_CHANGED_EVENT, bump);
    return () => window.removeEventListener(COURSE_SESSION_CHANGED_EVENT, bump);
  }, [enabled]);
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const read = () =>
      fetchCourseMap(controller.signal)
        .then((map) => setState({ map, failed: false }))
        .catch(() => {
          // Keep what is shown; conversations without a known course stay listed.
          if (!controller.signal.aborted) setState((previous) => ({ ...previous, failed: true }));
        });
    // The first read is immediate; refreshes wait for a burst of list updates to settle.
    let timer: number | undefined;
    if (loaded.current) timer = window.setTimeout(read, COURSE_MAP_DEBOUNCE_MS);
    else {
      loaded.current = true;
      void read();
    }
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [enabled, signature, attempt]);
  const current = enabled ? state : { map: EMPTY_COURSE_MAP, failed: false };
  return { ...current, retry: () => setAttempt((value) => value + 1) };
}

/**
 * The Gradus sidebar (the `tm` layout): new chat, search, the main places,
 * then the learner's conversations filed by course, and the account at the
 * foot. Collapsed on a wide screen it shrinks to an icon rail (expand, new
 * chat, search, the main places; the account at the foot); on a phone it is
 * the drawer AppShell slides in.
 */
export function TmSidebarShell({
  sessions = [],
  activeSessionId = null,
  liveSessionIds,
  loadingSessions = false,
  showSessions = false,
  onNewChat,
  onSelectSession,
  onRenameSession,
  onDeleteSession,
  onOrganizeSession,
}: SidebarShellProps) {
  const { t } = useTranslation();
  const router = useRouter();
  const pathname = usePathname() ?? "";
  const drawer = useSidebarDrawer();
  const { isMobile } = useDevice();
  const { sidebarCollapsed, setSidebarCollapsed } = useAppShell();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [newCourseOpen, setNewCourseOpen] = useState(false);
  const newCourseTriggerRef = useRef<HTMLButtonElement | null>(null);
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set());
  const [recentLimit, setRecentLimit] = useState(RECENT_PAGE);
  const headingId = useId();
  const collapsed = sidebarCollapsed && !isMobile;
  const { start: startCourse } = useCourseActions();
  const openPlanning = useCoursePlanningHandoff();

  const entries = MAIN_ENTRIES;
  const courseMap = useCourseMap(sessions, showSessions);
  const tree = useMemo(
    () => buildConversationTree(sessions, courseMap.map, new Date(), recentLimit),
    [sessions, courseMap.map, recentLimit],
  );

  // The course of the open conversation opens when that conversation is
  // opened (or first found); after that the learner may fold it.
  const activeCourseId = activeSessionId ? courseMap.map.sessions[activeSessionId]?.course_id : undefined;
  const revealKey = activeSessionId && activeCourseId ? `${activeSessionId}:${activeCourseId}` : "";
  const [revealed, setRevealed] = useState("");
  if (revealKey !== revealed) {
    setRevealed(revealKey);
    if (activeCourseId && !expanded.has(activeCourseId)) setExpanded(new Set([...expanded, activeCourseId]));
  }
  const isExpanded = (folder: CourseFolder) => expanded.has(folder.course.course_id);
  const toggleCourse = (courseId: string, open: boolean) =>
    setExpanded((previous) => {
      const next = new Set(previous);
      if (open) next.add(courseId);
      else next.delete(courseId);
      return next;
    });
  const openCourse = useCallback(
    (courseId: string) => {
      drawer?.close();
      router.push(courseDetailRoute(courseId));
    },
    [drawer, router],
  );
  // A new conversation on the course's path: "Start learning" for a finished
  // course, or for a course still being planned, its most recent outline
  // conversation if one already exists (falling back to the outline hand-off
  // only when none does). The folder opens first, so the conversation
  // is there when the list picks it up. The click must not also fold or open
  // the course.
  const startCourseConversation = (folder: CourseFolder, event: MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    drawer?.close();
    setExpanded((previous) => new Set(previous).add(folder.course.course_id));
    if (folder.planning) {
      const outline = latestOutlineSession(folder.course, sessions, courseMap.map);
      if (outline) {
        if (onSelectSession) void onSelectSession(outline.session_id);
        else router.push(chatSessionRoute(outline.session_id));
      } else {
        openPlanning(folder.course);
      }
    } else {
      startCourse({ course: folder.course });
    }
  };
  const selectSession = useCallback(
    (sessionId: string) => {
      drawer?.close();
      return onSelectSession?.(sessionId);
    },
    [drawer, onSelectSession],
  );
  const actions: ConversationActions | null =
    onSelectSession && onRenameSession && onDeleteSession && onOrganizeSession
      ? {
          onSelect: selectSession,
          onRename: onRenameSession,
          onDelete: onDeleteSession,
          onOrganize: onOrganizeSession,
        }
      : null;
  const treeNodes = useMemo<SidebarTreeNode[]>(
    () =>
      tree.courses.flatMap((folder): SidebarTreeNode[] => {
        const courseId = folder.course.course_id;
        return [
          { kind: "course", id: courseId, planning: folder.planning },
          ...(expanded.has(courseId)
            ? folder.sessions.map(
                (session): SidebarTreeNode => ({
                  kind: "session",
                  id: session.session_id,
                  parentId: courseId,
                }),
              )
            : []),
        ];
      }),
    [tree.courses, expanded],
  );
  const {
    treeRef: courseTreeRef,
    tabIndexFor: treeTabIndex,
    onItemFocus: onTreeItemFocus,
    onItemKeyDown: onTreeItemKeyDown,
  } = useSidebarTreeNavigation({
    nodes: treeNodes,
    isExpanded: (courseId) => expanded.has(courseId),
    onToggle: toggleCourse,
    onActivateCourse: openCourse,
    onActivateSession: (sessionId) => {
      void selectSession(sessionId);
    },
  });

  const startNewChat = useCallback(() => {
    drawer?.close();
    onNewChat?.();
    navigateTask("/chat", router.push);
  }, [drawer, onNewChat, router.push]);

  const handleNewChatClick = (event: MouseEvent<HTMLAnchorElement>) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button === 1) return;
    event.preventDefault();
    startNewChat();
  };

  // Shell shortcuts, installed once and bound to the latest handlers.
  const hotkeys = useRef<(event: KeyboardEvent) => void>(() => {});
  useLayoutEffect(() => {
    hotkeys.current = (event: KeyboardEvent) => {
      // The shortcut help (`?`, Ctrl/⌘ /) rides this existing listener.
      if (handleShortcutHelpKey(event)) return;
      if (matchesShortcut(event, SHORTCUTS.search)) {
        event.preventDefault();
        setPaletteOpen((value) => !value);
      } else if (matchesShortcut(event, SHORTCUTS.newChat)) {
        event.preventDefault();
        startNewChat();
      }
    };
  });
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => hotkeys.current(event);
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  const palette = paletteOpen ? (
    <CommandPalette
      open
      onClose={() => setPaletteOpen(false)}
      categories={entries.map((entry) => ({ id: entry.href, label: entry.label, icon: entry.icon, href: entry.href }))}
      sessions={sessions}
      onSelectSession={onSelectSession}
      onNewChat={startNewChat}
      resources={false}
    />
  ) : null;

  if (collapsed) {
    // The rail keeps the shell's places reachable while the list is out of
    // the way. Each item carries its own label, so an icon alone is enough.
    return (
      <aside className="tm-rail" aria-label={t("shell.sidebar")}>
        <div className="tm-rail-top">
          <Tooltip label={t("shell.expandSidebar")} side="right" as="div" className="tm-rail-slot">
            <button
              type="button"
              className="tm-rail-button"
              aria-label={t("shell.expandSidebar")}
              onClick={() => setSidebarCollapsed(false)}
            >
              <PanelLeftOpen size={18} strokeWidth={1.6} aria-hidden />
            </button>
          </Tooltip>
        </div>
        <nav className="tm-rail-nav" aria-label={t("shell.mainNavigation")}>
          <Tooltip label={t("shell.newChat")} shortcut={SHORTCUTS.newChat} side="right" as="div" className="tm-rail-slot">
            <Link
              href="/chat"
              prefetch={false}
              className="tm-rail-button"
              aria-label={t("shell.newChat")}
              onClick={handleNewChatClick}
              aria-keyshortcuts="Control+Shift+O Meta+Shift+O"
            >
              <SquarePen size={18} strokeWidth={1.6} aria-hidden />
            </Link>
          </Tooltip>
          <Tooltip label={t("shell.search")} shortcut={SHORTCUTS.search} side="right" as="div" className="tm-rail-slot">
            <button
              type="button"
              className="tm-rail-button"
              aria-label={t("shell.search")}
              aria-haspopup="dialog"
              aria-keyshortcuts="Control+K Meta+K"
              onClick={() => setPaletteOpen(true)}
            >
              <Search size={18} strokeWidth={1.6} aria-hidden />
            </button>
          </Tooltip>
          {entries.map((entry) => {
            const current = isEntryActive(pathname, entry.href);
            return (
              <Tooltip key={entry.href} label={t(entry.label)} side="right" as="div" className="tm-rail-slot">
                <Link
                  href={entry.href}
                  prefetch={false}
                  className="tm-rail-button"
                  aria-label={t(entry.label)}
                  aria-current={current ? "page" : undefined}
                >
                  <entry.icon size={18} strokeWidth={1.6} aria-hidden />
                </Link>
              </Tooltip>
            );
          })}
        </nav>
        <div className="tm-rail-foot">
          <AccountMenu />
        </div>
        {palette}
      </aside>
    );
  }

  const row = (session: SessionSummary, treeItem?: ConversationTreeItem) =>
    actions ? (
      <ConversationRow
        key={session.session_id}
        session={session}
        active={session.session_id === activeSessionId}
        live={Boolean(liveSessionIds?.has(session.session_id))}
        actions={actions}
        treeItem={treeItem}
      />
    ) : null;

  const hasConversations = tree.pinned.length + tree.recentCount > 0 || tree.courses.some((folder) => folder.sessions.length);

  return (
    <aside className="tm-sidebar" aria-label={t("shell.sidebar")}>
      <div className="tm-sidebar-head">
        <Wordmark />
        {isMobile ? (
          <button type="button" className="tm-icon-button" aria-label={t("shell.closeSidebar")} onClick={() => drawer?.close()}>
            <X size={18} strokeWidth={1.7} aria-hidden />
          </button>
        ) : (
          <Tooltip label={t("shell.collapseSidebar")} side="bottom">
            <button
              type="button"
              className="tm-icon-button"
              aria-label={t("shell.collapseSidebar")}
              onClick={() => setSidebarCollapsed(true)}
            >
              <PanelLeftClose size={18} strokeWidth={1.6} aria-hidden />
            </button>
          </Tooltip>
        )}
      </div>

      <nav className="tm-nav" aria-label={t("shell.mainNavigation")}>
        <Tooltip label={t("shell.newChat")} shortcut={SHORTCUTS.newChat} side="right" as="div" className="block w-full">
          <Link
            href="/chat"
            prefetch={false}
            className="tm-nav-item"
            onClick={handleNewChatClick}
            aria-keyshortcuts="Control+Shift+O Meta+Shift+O"
          >
            <SquarePen size={17} strokeWidth={1.6} aria-hidden />
            <span>{t("shell.newChat")}</span>
          </Link>
        </Tooltip>
        <Tooltip label={t("shell.search")} shortcut={SHORTCUTS.search} side="right" as="div" className="block w-full">
          <button
            type="button"
            className="tm-nav-item"
            aria-haspopup="dialog"
            aria-keyshortcuts="Control+K Meta+K"
            onClick={() => setPaletteOpen(true)}
          >
            <Search size={17} strokeWidth={1.6} aria-hidden />
            <span>{t("shell.search")}</span>
          </button>
        </Tooltip>
        {entries.map((entry) => {
          const current = isEntryActive(pathname, entry.href);
          return (
            <Link
              key={entry.href}
              href={entry.href}
              prefetch={false}
              className="tm-nav-item"
              aria-current={current ? "page" : undefined}
              onClick={() => drawer?.close()}
            >
              <entry.icon size={17} strokeWidth={1.6} aria-hidden />
              <span>{t(entry.label)}</span>
            </Link>
          );
        })}
      </nav>

      <div className="tm-sidebar-scroll">
        {showSessions && loadingSessions && (
          <div className="tm-skeleton" aria-busy="true" aria-label={t("shell.loadingConversations")}>
            {[0, 1, 2, 3].map((index) => (
              <span key={index} />
            ))}
          </div>
        )}

        {showSessions && !loadingSessions && actions && (
          <>
            {tree.pinned.length > 0 && (
              <section className="tm-section" aria-labelledby={`${headingId}-pinned`}>
                <h2 id={`${headingId}-pinned`} className="tm-section-title">
                  {t("shell.pinned")}
                </h2>
                <ul className="tm-rows">{tree.pinned.map((session) => row(session))}</ul>
              </section>
            )}

            {/* The course section stands even with no course yet: its "+" is
                how a new user creates the first one. */}
              <section className="tm-section" aria-labelledby={`${headingId}-courses`}>
                <div className="tm-section-head">
                  <h2 id={`${headingId}-courses`} className="tm-section-title">
                    {t("shell.courses")}
                  </h2>
                  <button
                    type="button"
                    ref={newCourseTriggerRef}
                    className="tm-icon-button tm-section-add"
                    aria-label={t("shell.course.new")}
                    aria-haspopup="dialog"
                    onClick={() => setNewCourseOpen(true)}
                  >
                    <Plus size={15} strokeWidth={1.8} aria-hidden />
                  </button>
                </div>
                {courseMap.failed && (
                  <p className="tm-note">
                    {t("shell.coursesFailed")}{" "}
                    <button type="button" className="tm-link-button" onClick={courseMap.retry}>
                      {t("shell.retry")}
                    </button>
                  </p>
                )}
                {tree.courses.length > 0 && (
                  <ul
                    ref={courseTreeRef}
                    role="tree"
                    aria-label={t("shell.courses")}
                    className="tm-rows"
                  >
                    {tree.courses.map((folder) => {
                      const open = isExpanded(folder);
                      const courseId = folder.course.course_id;
                      const courseNode: SidebarTreeNode = {
                        kind: "course",
                        id: courseId,
                        planning: folder.planning,
                      };
                      const listId = `${headingId}-${courseId}`;
                      return (
                        <li
                          key={courseId}
                          /* A course is not a choice: only its conversations carry aria-selected. */
                          /* eslint-disable-next-line jsx-a11y/role-has-required-aria-props */
                          role="treeitem"
                          aria-level={1}
                          aria-label={folder.course.name}
                          aria-expanded={open}
                          aria-controls={open ? listId : undefined}
                          tabIndex={treeTabIndex(courseNode)}
                          data-tree-key={`course:${courseId}`}
                          data-course-id={courseId}
                          onFocus={onTreeItemFocus}
                          onKeyDown={(event) => onTreeItemKeyDown(event, courseNode)}
                          onClick={(event) => {
                            const target = event.target as HTMLElement;
                            if (target.closest(".tm-course-menu-root")) return;
                            if (target !== event.currentTarget && !target.closest(".tm-course-row")) return;
                            toggleCourse(courseId, !open);
                          }}
                          className="tm-course"
                        >
                          <div className="tm-row tm-course-row">
                            <span className="tm-course-toggle">
                              {open ? (
                                <ChevronDown size={15} strokeWidth={1.8} aria-hidden />
                              ) : (
                                <ChevronRight size={15} strokeWidth={1.8} aria-hidden />
                              )}
                              <span className="tm-row-title">{folder.course.name}</span>
                              {folder.planning && <span className="tm-course-state">{t("shell.planning")}</span>}
                            </span>
                            {/* "+" continues the course: planning opens the outline conversation. */}
                            <button
                              type="button"
                              className="tm-row-more tm-course-new"
                              aria-label={t("shell.course.newConversation", { name: folder.course.name })}
                              onClick={(event) => startCourseConversation(folder, event)}
                            >
                              <Plus size={15} strokeWidth={1.8} aria-hidden />
                            </button>
                            {/* A course being planned has no page or name of its own yet,
                                but it can still be archived. */}
                            <CourseMenu
                              course={{ course_id: courseId, canonical_name: folder.course.name }}
                              withDetail={!folder.planning}
                              withRename={!folder.planning}
                              className="tm-row-more"
                              onNavigate={() => drawer?.close()}
                            />
                          </div>
                          {open && (
                            <ul
                              id={listId}
                              role="group"
                              className="tm-rows tm-course-rows"
                              aria-label={folder.course.name}
                            >
                              {folder.sessions.length ? (
                                folder.sessions.map((session) => {
                                  const sessionNode: SidebarTreeNode = {
                                    kind: "session",
                                    id: session.session_id,
                                    parentId: courseId,
                                  };
                                  const tabIndex = treeTabIndex(sessionNode);
                                  return row(session, {
                                    level: 2,
                                    tabIndex,
                                    dataKey: `session:${session.session_id}`,
                                    onFocus: onTreeItemFocus,
                                    onKeyDown: (event) => onTreeItemKeyDown(event, sessionNode),
                                  });
                                })
                              ) : (
                                <li className="tm-note">{t("shell.noCourseConversations")}</li>
                              )}
                            </ul>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>

            {(tree.recentCount > 0 || !hasConversations) && (
              <section className="tm-section" aria-labelledby={`${headingId}-recent`}>
                <h2 id={`${headingId}-recent`} className="tm-section-title">
                  {t("shell.conversations")}
                </h2>
                {tree.recent.map((group) => (
                  <div key={group.bucket} className="tm-bucket">
                    <h3 className="tm-bucket-title">{t(BUCKET_LABELS[group.bucket])}</h3>
                    <ul className="tm-rows">{group.sessions.map((session) => row(session))}</ul>
                  </div>
                ))}
                {tree.recentCount > recentLimit && (
                  <button
                    type="button"
                    className="tm-link-button tm-more"
                    onClick={() => setRecentLimit((value) => value + RECENT_PAGE)}
                  >
                    {t("shell.showMore")}
                  </button>
                )}
                {!hasConversations && <p className="tm-note">{t("shell.noConversations")}</p>}
              </section>
            )}
          </>
        )}
      </div>

      <div className="tm-sidebar-foot">
        <AccountMenu onNavigate={() => drawer?.close()} />
      </div>
      {palette}
      {newCourseOpen && (
        <TmNewCourseDialog
          onClose={() => setNewCourseOpen(false)}
          returnFocusRef={newCourseTriggerRef}
          onNavigate={() => drawer?.close()}
        />
      )}
    </aside>
  );
}
