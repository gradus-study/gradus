// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useTranslation } from "react-i18next";

import {
  COURSE_SESSION_CHANGED_EVENT,
  createCourseLearningSession,
  listCourses,
  type Course,
} from "@/lib/course-api";
import { fetchCourseMap, type CourseMap } from "@/lib/course-map-api";
import { fetchMasteryTopic, fetchMasteryTopics, type MasteryTopic } from "@/lib/learning-api";
import { chatSessionRoute } from "@/lib/learning-routes";
import { MASTERY_OPENING_SCOPE, learningConversationRoute, masteryOpeningMessage } from "@/lib/mastery-mode";
import { notify } from "@/lib/notifications";
import { setPendingPrompt } from "@/lib/pending-prompt";
import { listAllSessions, type SessionSummary } from "@/lib/session-api";
import { subscribeSessionChanges } from "@/lib/session-events";
import { moveWithinChat } from "@/lib/workspace-scope";

import { latestLearningSession, type CourseSummary } from "./my-learning";

export interface CourseData {
  courses: Course[];
  topics: MasteryTopic[];
  map: CourseMap;
  sessions: SessionSummary[];
  /** When this was read (epoch ms): "last studied" and "idle" are reckoned from it. */
  now: number;
}

type State = { status: "loading" } | { status: "failed" } | { status: "ready"; data: CourseData };

/**
 * The courses, their paths, the conversation → course map and the
 * conversations, read together. With `pathOf`, only that course's path is
 * read (a course page); otherwise every active path ("My learning").
 *
 * Read again when a course or a conversation's course changes, or the
 * conversation list does; a refresh keeps what is shown until it lands.
 */
export function useCourseData(options: { status?: "active" | ""; pathOf?: (courses: Course[]) => string | null } = {}) {
  const { status = "active", pathOf } = options;
  const [state, setState] = useState<State>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const reload = useCallback(() => setAttempt((value) => value + 1), []);

  useEffect(() => {
    const bump = () => setAttempt((value) => value + 1);
    window.addEventListener(COURSE_SESSION_CHANGED_EVENT, bump);
    const unsubscribe = subscribeSessionChanges(bump);
    return () => {
      window.removeEventListener(COURSE_SESSION_CHANGED_EVENT, bump);
      unsubscribe();
    };
  }, []);

  useEffect(() => {
    let alive = true;
    const load = async (): Promise<CourseData> => {
      const [courses, map, sessions] = await Promise.all([
        listCourses({ status }).then((result) => result.courses ?? []),
        fetchCourseMap(),
        listAllSessions(),
      ]);
      let topics: MasteryTopic[];
      if (pathOf) {
        const pathId = pathOf(courses);
        topics = pathId ? [await fetchMasteryTopic(pathId).catch(() => null)].filter((topic): topic is MasteryTopic => Boolean(topic)) : [];
      } else {
        topics = await fetchMasteryTopics();
      }
      return { courses, topics, map, sessions, now: Date.now() };
    };
    load()
      .then((data) => {
        if (alive) setState({ status: "ready", data });
      })
      .catch(() => {
        // A failed refresh keeps the page that is shown.
        if (alive) setState((previous) => (previous.status === "ready" ? previous : { status: "failed" }));
      });
    return () => {
      alive = false;
    };
    // `pathOf` is read when a load starts; a new function each render must not reload.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status, attempt]);

  const retry = useCallback(() => {
    setState({ status: "loading" });
    reload();
  }, [reload]);

  return { state, reload, retry };
}

/**
 * Opening a course's conversations: continue its newest learning conversation, start one, or
 * review.
 *
 * The planning conversation is not a learning conversation. When a newly confirmed
 * course has only that one, "continue" creates a study conversation already bound to the course
 * instead of dropping the learner back into the outline.
 */
export function useCourseActions() {
  const router = useRouter();
  const { t } = useTranslation();
  // Creating the saved conversation is a round trip, so a double click must not queue a second one.
  const creating = useRef(false);
  const openChat = useCallback(
    (path: string) => {
      if (!moveWithinChat(path)) router.push(path);
    },
    [router],
  );
  const start = useCallback(
    // The sidebar's course row has the course map's course, not a summary; only the path matters.
    (summary: { course: Pick<Course, "path_id"> }) =>
      openChat(learningConversationRoute(summary.course.path_id, "study")),
    [openChat],
  );
  const resume = useCallback(
    async (summary: Pick<CourseSummary, "course" | "sessions">) => {
      const last = latestLearningSession(summary.sessions);
      if (last) openChat(chatSessionRoute(last.session_id));
      else {
        if (creating.current) return;
        creating.current = true;
        try {
          const created = await createCourseLearningSession(summary.course.course_id);
          openChat(chatSessionRoute(created.session.session_id));
        } catch {
          notify(t("shell.course.changeFailed"), { tone: "error" });
        } finally {
          creating.current = false;
        }
      }
    },
    [openChat, t],
  );
  const review = useCallback(
    (summary: Pick<CourseSummary, "course" | "dueTitles">) => {
      // Pressing "review" is the request: the conversation opens by sending it.
      setPendingPrompt(
        masteryOpeningMessage("review", t, { dueTitles: summary.dueTitles.slice(0, 5) }),
        MASTERY_OPENING_SCOPE,
      );
      openChat(learningConversationRoute(summary.course.path_id, "review"));
    },
    [openChat, t],
  );
  return { start, resume, review };
}
