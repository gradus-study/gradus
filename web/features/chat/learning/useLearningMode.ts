"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import {
  useChatStateAdapter,
  type SessionConfiguration,
} from "@/features/chat/ChatStateAdapter";
import { useCourseAdoptPath, useCourseSession } from "@/hooks/useCourseSession";
import { useMasteryOpening } from "@/hooks/useMasteryOpening";
import { useMasteryPathActivity } from "@/hooks/useMasteryPathActivity";
import { COURSE_DRAFT_CHANGED_EVENT } from "@/lib/course-api";
import {
  fetchMasteryTopic,
  setMasterySessionMode as saveMasterySessionMode,
  type MasteryTopic,
} from "@/lib/learning-api";
import { masteryCapabilityForMode } from "@/core/turn/mastery-capability";
import { normalizeMasteryMode, type MasteryMode } from "@/lib/mastery-mode";
import { notify } from "@/lib/notifications";
import { consumePendingPrompt } from "@/lib/pending-prompt";
import { MASTERY_WORKSPACE_MODE } from "@/core/turn/workspace-mode";

/**
 * What a new conversation in learning mode is configured with: the
 * tutor loop for its type (the outline type runs DeepTutor's mastery agent,
 * study and review run tm_mastery), and the course path it was opened on —
 * none for a conversation that starts outside a course, whose first
 * turn the backend matches to a course.
 */
export function learningDraftConfiguration({
  pathId = null,
  kind = "study",
}: { pathId?: string | null; kind?: string | null } = {}): SessionConfiguration {
  const mode = normalizeMasteryMode(kind);
  return {
    workspaceMode: MASTERY_WORKSPACE_MODE,
    capability: masteryCapabilityForMode(mode),
    masteryPathId: pathId?.trim() || null,
    masterySessionMode: mode,
    knowledgeBases: [],
  };
}

/** A new conversation back in normal mode: none of learning mode's state. */
export const NORMAL_DRAFT_CONFIGURATION: SessionConfiguration = {
  workspaceMode: null,
  capability: null,
  masteryPathId: null,
  masterySessionMode: null,
  knowledgeBases: [],
};

/** The knowledge bases a course path's turns read: its available sources. */
export function topicKnowledgeBases(topic: MasteryTopic | null): string[] {
  return (
    topic?.sources
      .filter((source) => source.kind === "knowledge_base" && source.available && source.source_id)
      .map((source) => String(source.source_id)) ?? []
  );
}

/**
 * Where the tutor is on the course map. The id matters as much as the name:
 * the outline highlights by id.
 */
export function currentWaypoint(topic: MasteryTopic, fallback: string, allComplete: string) {
  if (topic.next.knowledge_point_name) {
    return { id: topic.next.knowledge_point_id, name: topic.next.knowledge_point_name };
  }
  for (const region of topic.map.modules) {
    const point = region.knowledge_points.find((item) => item.status !== "mastered");
    if (point) return { id: point.id, name: point.name };
  }
  return { id: "", name: topic.map.complete ? allComplete : fallback };
}

/**
 * Learning mode of the one chat page. The chat page renders every
 * conversation; this hook supplies what learning mode adds, read from the
 * conversation itself (its workspace mode is learning mode):
 *
 * - the course path's map (outline, progress, waypoint) and its activity;
 * - the conversation type (outline / study / review) and the tutor loop it
 *   runs, kept on the turn's capability;
 * - the conversation's course (binding, proposal cards) and, once it belongs
 *   to a course, that course's path for its next turns — in place;
 * - the opening a hand-off asked for, the tutor's suggested question, and the
 *   moment a point becomes mastered;
 * - switching a new conversation between the two modes, in place.
 *
 * `routeSessionId` is the conversation the URL names: until the chat state
 * holds it, nothing here acts on the conversation still on screen.
 */
export function useLearningMode({
  routeSessionId,
  sessionLoading,
  submit,
}: {
  routeSessionId: string | null;
  sessionLoading: boolean;
  /** Sends a turn the way the composer does; false when it was refused. */
  submit: (content: string) => boolean;
}) {
  const { t } = useTranslation();
  const {
    state,
    configureSession,
    setCapability,
    setMasteryPathId,
    setMasterySessionMode,
    loadSession,
  } = useChatStateAdapter();
  const active = state.workspaceMode === MASTERY_WORKSPACE_MODE;
  const pathId = active ? state.masteryPathId?.trim() || null : null;
  const sessionId = state.sessionId ?? null;
  const sessionMode: MasteryMode = normalizeMasteryMode(state.masterySessionMode);
  // A new conversation's URL names none, and right after /chat/A → /chat the
  // chat state still holds A for a frame: a draft only counts once its
  // session differs from the one selected when the URL changed.
  const [draftGuard, setDraftGuard] = useState(() => ({
    route: routeSessionId,
    previous: routeSessionId ? null : state.sessionId,
  }));
  if (draftGuard.route !== routeSessionId) {
    setDraftGuard({ route: routeSessionId, previous: routeSessionId ? null : state.sessionId });
  }
  const draftRoute = draftGuard.route === routeSessionId ? draftGuard : { previous: state.sessionId };
  const settled =
    !sessionLoading &&
    (routeSessionId
      ? state.sessionId === routeSessionId
      : !state.sessionId || state.sessionId !== draftRoute.previous);
  const hasMessages = state.messages.length > 0;

  // A draft save, restore, abandon or confirm appends a quiet line to the
  // conversation on the server. Reload the session so it appears without a page refresh.
  // Abandoning also removes the course path: once the line is in, leave learning mode so the map
  // panel never raises a load error for a path that no longer exists.
  useEffect(() => {
    if (typeof window === "undefined") return;
    const onDraftChanged = (event: Event) => {
      const detail = (event as CustomEvent<{ pathId?: string; kind?: string }>).detail;
      if (!sessionId) return;
      if (detail?.pathId && detail.pathId !== pathId && detail.pathId !== state.masteryPathId) {
        return;
      }
      void loadSession(sessionId, { revalidate: true })
        .catch(() => {
          // The line is cosmetic; the draft itself has already been saved.
        })
        .finally(() => {
          if (detail?.kind === "abandoned") configureSession(NORMAL_DRAFT_CONFIGURATION);
        });
    };
    window.addEventListener(COURSE_DRAFT_CHANGED_EVENT, onDraftChanged);
    return () => window.removeEventListener(COURSE_DRAFT_CHANGED_EVENT, onDraftChanged);
  }, [configureSession, loadSession, pathId, sessionId, state.masteryPathId]);

  // ── The course path's map ────────────────────────────────────────────
  const activity = useMasteryPathActivity(pathId);
  const [topicState, setTopicState] = useState<{ pathId: string; topic: MasteryTopic } | null>(null);
  const [topicFailed, setTopicFailed] = useState<string | null>(null);
  useEffect(() => {
    if (!pathId) return;
    let alive = true;
    void fetchMasteryTopic(pathId, { cache: "no-store" })
      .then((topic) => {
        if (alive) setTopicState({ pathId, topic });
      })
      .catch(() => {
        // The conversation still works without its map; the side panel says
        // the map could not be loaded.
        if (alive) setTopicFailed(pathId);
      });
    return () => {
      alive = false;
    };
  }, [activity.revision, pathId]);
  const topic = pathId && topicState?.pathId === pathId ? topicState.topic : null;
  const topicError = Boolean(pathId && !topic && topicFailed === pathId);

  // A turn that just ended is when the map most likely moved (grading and
  // assessments happen inside one); the socket may be missing behind a proxy.
  const wasStreamingRef = useRef(false);
  const refreshActivity = activity.refresh;
  useEffect(() => {
    if (wasStreamingRef.current && !state.isStreaming && pathId) refreshActivity();
    wasStreamingRef.current = state.isStreaming;
  }, [pathId, refreshActivity, state.isStreaming]);

  // ── The turn's tutor loop and sources ────────────────────────────────
  // The capability follows the conversation type: asserted here, at the
  // conversation, since nothing else in learning mode offers a choice.
  const wantedCapability = masteryCapabilityForMode(sessionMode);
  useEffect(() => {
    if (!active || !settled || state.isStreaming) return;
    if (state.activeCapability !== wantedCapability) setCapability(wantedCapability);
  }, [active, setCapability, settled, state.activeCapability, state.isStreaming, wantedCapability]);
  // A course path's turns read its knowledge bases: set when the conversation
  // opens on the path (or its sources change), then the learner's to change.
  const knowledgeBases = useMemo(() => topicKnowledgeBases(topic), [topic]);
  const appliedSourcesRef = useRef("");
  useEffect(() => {
    if (!active || !settled || !topic || state.isStreaming) return;
    const key = `${state.sessionKey}:${pathId}:${knowledgeBases.join("\n")}`;
    if (appliedSourcesRef.current === key) return;
    appliedSourcesRef.current = key;
    configureSession({ knowledgeBases });
  }, [active, configureSession, knowledgeBases, pathId, settled, state.isStreaming, state.sessionKey, topic]);

  // ── The conversation's course ────────────────────────────────────────
  const courseSessionId = active && settled ? state.sessionId : null;
  const { view: courseView, liveProposals } = useCourseSession({
    sessionId: courseSessionId,
    isStreaming: state.isStreaming,
    tmCourse: courseSessionId ? state.tmCourse : null,
  });
  // Once the conversation belongs to a course, its next turns carry that
  // course's path, and its map appears beside it, in place.
  const adoptPath = useCallback(
    (next: string) => {
      if (state.workspaceMode === MASTERY_WORKSPACE_MODE) setMasteryPathId(next);
    },
    [setMasteryPathId, state.workspaceMode],
  );
  useCourseAdoptPath({
    view: courseView,
    sessionId: courseSessionId,
    currentPathId: pathId ?? "",
    isStreaming: state.isStreaming,
    onAdopt: adoptPath,
  });

  // ── Conversation type ────────────────────────────────────────────────
  const [modeBusy, setModeBusy] = useState(false);
  const changeMode = useCallback(
    (next: MasteryMode) => {
      const sessionId = state.sessionId;
      if (!sessionId || !pathId) {
        // Nothing said yet: the first turn carries it.
        setMasterySessionMode(next);
        return;
      }
      setModeBusy(true);
      void saveMasterySessionMode(pathId, sessionId, next)
        .then(() => setMasterySessionMode(next))
        .catch((reason: unknown) => {
          notify(reason instanceof Error ? reason.message : t("The mode could not be changed"), {
            tone: "error",
          });
        })
        .finally(() => setModeBusy(false));
    },
    [pathId, setMasterySessionMode, state.sessionId, t],
  );

  // ── Switching a new conversation's mode, in place ────────────────────
  const enter = useCallback(
    (options?: { pathId?: string | null; kind?: string | null }) =>
      configureSession(learningDraftConfiguration(options)),
    [configureSession],
  );
  const leave = useCallback(() => configureSession(NORMAL_DRAFT_CONFIGURATION), [configureSession]);

  // ── The opening, the hand-off's line, the suggested question ─────────
  useMasteryOpening({
    pathId: pathId ?? "",
    topicReady: Boolean(active && topic),
    hasMessages,
    sessionLoading: !settled,
    sessionError: null,
    sessionMode,
    isStreaming: state.isStreaming,
    submit,
  });
  // A line another page wrote for the learner to read and send (the board's
  // "tutor me on…"): consumed once learning mode is on screen.
  const [pendingPrompt, setPendingPrompt] = useState<string | null>(null);
  useEffect(() => {
    if (!active) return;
    const pending = consumePendingPrompt("mastery_path");
    // eslint-disable-next-line react-hooks/set-state-in-effect -- read once from session storage.
    if (pending) setPendingPrompt(pending);
  }, [active]);
  const takePendingPrompt = useCallback(() => setPendingPrompt(null), []);

  // ── A point crossing into "mastered" ─────────────────────────────────
  const priorStatusRef = useRef<{ pathId: string; status: Map<string, string> } | null>(null);
  const celebrationCounterRef = useRef(0);
  const [celebration, setCelebration] = useState<{ key: number; pointId: string } | null>(null);
  useEffect(() => {
    if (!topic || !pathId) return;
    const next = new Map<string, string>();
    for (const region of topic.map.modules) {
      for (const point of region.knowledge_points) next.set(point.id, point.status);
    }
    const prior = priorStatusRef.current?.pathId === pathId ? priorStatusRef.current.status : null;
    priorStatusRef.current = { pathId, status: next };
    if (!prior) return;
    for (const [pointId, status] of next) {
      const before = prior.get(pointId);
      if (before && before !== "mastered" && status === "mastered") {
        celebrationCounterRef.current += 1;
        // A map refetch is the only signal that a point became mastered.
        setCelebration({ key: celebrationCounterRef.current, pointId });
        return;
      }
    }
  }, [pathId, topic]);
  const endCelebration = useCallback(() => setCelebration(null), []);

  const kbDisplayNames = useMemo(
    () =>
      Object.fromEntries(
        (topic?.sources ?? [])
          .filter((source) => source.kind === "knowledge_base" && source.source_id && source.label)
          .map((source) => [String(source.source_id), source.label]),
      ),
    [topic],
  );

  return {
    active,
    sessionId,
    pathId,
    isStreaming: state.isStreaming,
    topic,
    topicError,
    sessionMode,
    modeBusy,
    changeMode,
    enter,
    leave,
    courseSessionId,
    courseView,
    liveProposals,
    pendingPrompt,
    takePendingPrompt,
    celebration,
    endCelebration,
    kbDisplayNames,
  };
}

export type LearningMode = ReturnType<typeof useLearningMode>;
