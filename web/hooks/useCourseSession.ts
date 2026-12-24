"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  COURSE_SESSION_CHANGED_EVENT,
  getCourseSession,
  type CourseSessionView,
  type Proposal,
} from "@/lib/course-api";
import {
  courseAdoptedPath,
  type SessionCourseMeta,
} from "@/lib/course-binding";

const COURSE_VIEW_RETRY_MS = 1500;

/**
 * The course a conversation belongs to, as the course REST view states it
 * (`GET /api/courses/sessions/{sid}`).
 *
 * `sessionId` must be the conversation the route names once the chat state
 * holds it, never the adapter's selected session while the route is still
 * loading: that may be the previous conversation, and acting on its course
 * would change the wrong conversation.
 *
 * Re-read when the conversation changes, when a turn ends, when a
 * `SESSION_META {tm_course}` frame names a different course or state, and
 * after any binding change made through `lib/course-api`. REST changes push
 * nothing to the client, so this is how the header and the
 * cards learn of them.
 */
export function useCourseSession({
  sessionId,
  isStreaming,
  tmCourse,
}: {
  sessionId: string | null;
  isStreaming: boolean;
  tmCourse?: SessionCourseMeta | null;
}) {
  const [view, setView] = useState<{
    sessionId: string;
    value: CourseSessionView;
  } | null>(null);
  const [nonce, setNonce] = useState(0);
  const refresh = useCallback(() => setNonce((value) => value + 1), []);
  const frameKey = tmCourse ? `${tmCourse.status}:${tmCourse.course_id}` : "";

  useEffect(() => {
    if (!sessionId || isStreaming) return;
    let active = true;
    let retry: ReturnType<typeof setTimeout> | null = null;
    const read = (attempt: number) => {
      void getCourseSession(sessionId)
        .then((value) => {
          if (active) setView({ sessionId, value });
        })
        .catch(() => {
          // A network blip or a conversation the course tables have not seen
          // yet: retry once, then keep what is showing. Until a read succeeds
          // no proposal card is drawn (see `liveProposals`).
          if (active && attempt === 0) {
            retry = setTimeout(() => read(1), COURSE_VIEW_RETRY_MS);
          }
        });
    };
    read(0);
    return () => {
      active = false;
      if (retry) clearTimeout(retry);
    };
  }, [frameKey, isStreaming, nonce, sessionId]);

  useEffect(() => {
    if (!sessionId || typeof window === "undefined") return;
    const onChange = (event: Event) => {
      const detail = (event as CustomEvent<{ sessionId?: string }>).detail;
      if (!detail?.sessionId || detail.sessionId === sessionId) refresh();
    };
    window.addEventListener(COURSE_SESSION_CHANGED_EVENT, onChange);
    return () => window.removeEventListener(COURSE_SESSION_CHANGED_EVENT, onChange);
  }, [refresh, sessionId]);

  const current = view && view.sessionId === sessionId ? view.value : null;
  // Null until the server's record of this conversation has been read: the
  // persisted stream copy of a card says "open" even after it was settled, so
  // cards are drawn only against a successful read.
  const liveProposals = useMemo(() => {
    if (!current) return null;
    const byId: Record<string, Proposal> = {};
    for (const proposal of current.proposals ?? []) {
      byId[proposal.proposal_id] = proposal;
    }
    return byId;
  }, [current]);

  return { view: current, liveProposals, refresh };
}

/**
 * A learning conversation that comes to belong to a
 * course takes its course's path. Learning is a mode of the one chat page,
 * so the conversation stays on screen; only the path its next turns
 * carry (and the outline beside it) changes. Applied once the turn has ended,
 * never mid-stream.
 */
export function useCourseAdoptPath({
  view,
  sessionId,
  currentPathId,
  isStreaming,
  onAdopt,
}: {
  view: CourseSessionView | null;
  sessionId: string | null;
  currentPathId: string;
  isStreaming: boolean;
  onAdopt: (pathId: string) => void;
}) {
  const adoptedRef = useRef("");
  useEffect(() => {
    const pathId = courseAdoptedPath({
      status: view?.binding?.state,
      course: view?.course,
      sessionId,
      turnRunning: isStreaming,
    });
    // Out of its course (removed, or not filed yet): the next binding is new,
    // even to the same course, and is taken again.
    if (!currentPathId && view?.binding?.state !== "bound") adoptedRef.current = "";
    if (!pathId || pathId === currentPathId) return;
    const key = `${sessionId}:${pathId}`;
    if (adoptedRef.current === key) return;
    adoptedRef.current = key;
    onAdopt(pathId);
  }, [currentPathId, isStreaming, onAdopt, sessionId, view]);
}
