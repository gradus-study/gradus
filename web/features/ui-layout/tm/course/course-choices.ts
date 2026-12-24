// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useEffect, useState } from "react";

import { useChatStateAdapter } from "@/features/chat/ChatStateAdapter";
import {
  COURSE_SESSION_CHANGED_EVENT,
  getCourseSession,
  listCourses,
  type Course,
  type CourseSessionView,
} from "@/lib/course-api";
import { courseBindingState } from "@/lib/course-binding";

/**
 * What the course chip offers: the learner's courses a conversation can join
 * (active and out of planning; a planning course is not yet something to
 * learn in).
 */
export function courseChoices(courses: readonly Course[]): Course[] {
  return courses.filter((course) => course.status === "active" && course.path_status === "final" && course.path_id);
}

export type ChipBindingState = ReturnType<typeof courseBindingState>;

/**
 * The conversation's binding, read from the course API (the binding row, not
 * the sidebar's course map, which also files path-only conversations under a
 * course they have no binding with). A conversation not created yet has no
 * binding; its course is the one whose path the page is on.
 */
export function chipCourse({
  view,
  courses,
  sessionId,
  pathId,
}: {
  view: CourseSessionView | null;
  courses: readonly Course[];
  sessionId: string | null;
  pathId?: string | null;
}): { state: ChipBindingState; course: Course | null; proposalId?: string } {
  if (!sessionId) {
    const course = pathId ? courses.find((item) => item.path_id === pathId) ?? null : null;
    return { state: "none", course };
  }
  const state = courseBindingState(view?.binding);
  const course = state === "bound" ? view?.course ?? null : null;
  const proposalId =
    state === "pending"
      ? [...(view?.proposals ?? [])].reverse().find((proposal) => proposal.status === "open")?.proposal_id
      : undefined;
  return { state, course, proposalId };
}

type Loaded<T> = { key: string; value: T } | null;

/**
 * The chip's data: the learner's active courses, and the conversation's
 * binding. Read again when a request changes a conversation's course (bind,
 * unbind, create) or `refreshKey` changes (a turn ended and may have filed
 * it). A view belongs to the conversation it was read for: while another
 * conversation's view is still loading, there is none.
 */
export function useCourseChip(enabled: boolean, sessionId: string | null, refreshKey = "") {
  const [attempt, setAttempt] = useState(0);
  const [courses, setCourses] = useState<Loaded<Course[]>>(null);
  const [view, setView] = useState<Loaded<CourseSessionView | null>>(null);
  const viewKey = sessionId ?? "";

  useEffect(() => {
    if (!enabled || typeof window === "undefined") return;
    const bump = () => setAttempt((value) => value + 1);
    window.addEventListener(COURSE_SESSION_CHANGED_EVENT, bump);
    return () => window.removeEventListener(COURSE_SESSION_CHANGED_EVENT, bump);
  }, [enabled]);

  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    listCourses({ status: "active" })
      .then((result) => {
        if (alive) setCourses({ key: "", value: result.courses ?? [] });
      })
      .catch(() => {
        if (alive) setCourses({ key: "", value: [] });
      });
    return () => {
      alive = false;
    };
  }, [enabled, attempt]);

  useEffect(() => {
    if (!enabled || !sessionId) return;
    let alive = true;
    getCourseSession(sessionId)
      .then((result) => {
        if (alive) setView({ key: sessionId, value: result });
      })
      .catch(() => {
        if (alive) setView({ key: sessionId, value: null });
      });
    return () => {
      alive = false;
    };
  }, [enabled, sessionId, attempt, refreshKey]);

  const viewLoaded = !sessionId || view?.key === viewKey;
  return {
    courses: courses?.value ?? [],
    view: sessionId && view?.key === viewKey ? view.value : null,
    loaded: enabled && courses !== null && viewLoaded,
    refresh: () => setAttempt((value) => value + 1),
  };
}

/**
 * After "remove from course": the server cleared the conversation's
 * remembered course path, so the conversation held in the chat state
 * must not send it again with its next turn. It stays on screen: a learning
 * conversation out of its course is an unfiled one, in place.
 */
export function useLeaveCourse() {
  const { state, setMasteryPathId } = useChatStateAdapter();
  const selected = state.sessionId;
  return useCallback(
    (sessionId: string) => {
      if (selected === sessionId) setMasteryPathId(null);
    },
    [selected, setMasteryPathId],
  );
}
