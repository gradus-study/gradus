"use client";
// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/settings/sections/ArchivedChatsSettingsSection.tsx.

import { useCallback, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { useTranslation } from "react-i18next";

import { useAppShell } from "@/context/AppShellContext";
import {
  fetchMasteryTopicIndex,
  type MasteryTopicLabel,
} from "@/lib/learning-api";
import {
  deleteSession,
  listAllSessions,
  sessionWorkspaceId,
  updateSessionOrganization,
  type SessionSummary,
} from "@/lib/session-api";
import { restoreCourse as restoreCourseApi, type Course } from "@/lib/course-api";
import {
  collectArchivedConversations,
  type ArchiveBuckets,
  type ArchivedConversation,
} from "@/lib/session-archive";
import { notifySessionsChanged } from "@/lib/session-events";
import { sessionRoute } from "@/lib/mastery-session";
import { navigateTask } from "@/lib/workspace-scope";
import {
  courseSessions,
  timeMs,
} from "@/features/ui-layout/tm/learning/my-learning";
import { loadArchivedCourses, type ArchivedCourseData } from "./ArchivedCourses";

export interface ArchiveCourseGroup {
  course: Course;
  sessions: SessionSummary[];
}

/**
 * The archive's load / restore / delete pipeline, shared by the admin archive
 * page and the user Archive tab. One read brings
 * sessions, topic/collection labels and archived courses together so nothing
 * shifts after first paint; `mutate` runs an operation, reloads, and reports
 * partial failures the same way in both surfaces.
 */
export function useArchiveData() {
  const { t } = useTranslation();
  const router = useRouter();
  const { activeSessionId, setActiveSessionId } = useAppShell();
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [topics, setTopics] = useState<MasteryTopicLabel[]>([]);
  const [courses, setCourses] = useState<ArchivedCourseData | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    const [nextSessions, nextTopics, nextCourses] =
      await Promise.all([
        listAllSessions({ force: true, allWorkspaces: true }),
        fetchMasteryTopicIndex().catch(() => [] as MasteryTopicLabel[]),
        loadArchivedCourses(),
      ]);
    setSessions(nextSessions);
    setTopics(nextTopics);
    setCourses(nextCourses);
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      await load();
    } catch {
      setError(t("Unable to load archived chats. Please try again."));
    } finally {
      setLoading(false);
    }
  }, [load, t]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const buckets = useMemo(
    () =>
      collectArchivedConversations({
        sessions,
        masteryTopics: topics,
      }),
    [sessions, topics],
  );

  const conversations = useMemo(
    () =>
      [...buckets.chat, ...buckets.mastery].sort(
        (a, b) => b.session.updated_at - a.session.updated_at,
      ),
    [buckets],
  );

  const courseGroups = useMemo<ArchiveCourseGroup[]>(
    () =>
      (courses?.courses ?? [])
        .map((course) => ({
          course,
          sessions: courseSessions(course.course_id, courses!.map, sessions),
        }))
        .sort((a, b) => timeMs(b.course.updated_at) - timeMs(a.course.updated_at)),
    [courses, sessions],
  );

  const mutate = useCallback(
    async (id: string, operation: () => Promise<void>) => {
      if (busy) return;
      setBusy(id);
      setError("");
      try {
        await operation();
        await load();
      } catch {
        setError(
          t("Some changes could not be completed. Please refresh and try again."),
        );
        await load().catch(() => {});
      } finally {
        notifySessionsChanged();
        setBusy(null);
      }
    },
    [busy, load, t],
  );

  const open = useCallback(
    (id: string) => {
      const session = sessions.find((row) => row.session_id === id);
      if (session) {
        setActiveSessionId(id);
        navigateTask(sessionRoute(session), router.push);
      }
    },
    [sessions, setActiveSessionId, router],
  );

  const remove = useCallback(
    async (sessionId: string) => {
      await deleteSession(
        sessionId,
        sessionWorkspaceId(sessions.find((item) => item.session_id === sessionId)),
      );
      if (activeSessionId === sessionId) setActiveSessionId(null);
    },
    [sessions, activeSessionId, setActiveSessionId],
  );

  /**
   * Bulk permanent delete for the Demo archive toolbar.
   * There is no bulk endpoint, so each chat goes through the same per-item
   * delete API; failures are collected instead of aborting the run, and the
   * caller reports the count while the failed rows stay in the list.
   * Returns null when another operation is already running so the caller
   * keeps its dialog and selection untouched. Deletes
   * run at most four at a time to stay gentle on the backend.
   */
  const removeMany = useCallback(
    async (ids: string[]): Promise<{ deleted: string[]; failed: string[] } | null> => {
      if (busy) return null;
      setBusy("bulk");
      setError("");
      const deleted: string[] = [];
      const failed: string[] = [];
      const queue = [...ids];
      const worker = async () => {
        while (queue.length > 0) {
          const id = queue.shift()!;
          try {
            await deleteSession(
              id,
              sessionWorkspaceId(
                sessions.find((item) => item.session_id === id),
              ),
            );
            deleted.push(id);
          } catch {
            failed.push(id);
          }
        }
      };
      await Promise.all(
        Array.from({ length: Math.min(4, ids.length) }, () => worker()),
      );
      if (activeSessionId && deleted.includes(activeSessionId)) {
        setActiveSessionId(null);
      }
      await load().catch(() => {});
      notifySessionsChanged();
      setBusy(null);
      return { deleted, failed };
    },
    [busy, sessions, activeSessionId, setActiveSessionId, load],
  );

  const restoreConversation = useCallback(
    (sessionId: string) =>
      mutate(`restore:${sessionId}`, async () => {
        await updateSessionOrganization(
          sessionId,
          { archived: false },
          sessionWorkspaceId(
            sessions.find((item) => item.session_id === sessionId),
          ),
        );
      }),
    [mutate, sessions],
  );

  const restoreCourse = useCallback(
    (course: Course) =>
      mutate(`course:${course.course_id}`, async () => {
        await restoreCourseApi(course.course_id);
      }),
    [mutate],
  );

  return {
    sessions,
    courses,
    loading,
    error,
    busy,
    buckets,
    conversations,
    courseGroups,
    load,
    refresh,
    mutate,
    open,
    remove,
    removeMany,
    restoreConversation,
    restoreCourse,
  };
}

export type { ArchiveBuckets, ArchivedConversation };
