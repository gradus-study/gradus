"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { useTranslation } from "react-i18next";

import { CourseOutlinePrompt } from "@/components/chat/home/CourseOutlinePrompt";
import { CourseDraftCard } from "@/components/space/learning/CourseDraftCard";
import { topicDisplayName } from "@/components/space/learning/format";
import { LevelUpCelebration } from "@/components/space/learning/LevelUpCelebration";
import { StudyOutline } from "@/components/space/learning/StudyOutline";
import { LearningPanelSection } from "@/features/ui-layout/tm/chat/LearningPanelSection";
import type { MessageItem } from "@/features/chat/ChatStateAdapter";
import { courseOnPath } from "@/lib/course-binding";
import { learningConversationRoute } from "@/lib/mastery-mode";

import { currentWaypoint, type LearningMode } from "./useLearningMode";

/** One line under the header: what a conversation type is not. */
const TYPE_NOTES: Record<string, string> = {
  outline: "Nothing is being taught yet — this mode agrees on what you will learn.",
  review: "This mode re-tests what you have already learned. It will not teach anything new.",
};

/** The waypoint the tutor is on, named for the composer's placeholder. */
export function useLearningWaypoint(learning: LearningMode) {
  const { t } = useTranslation();
  const topic = learning.topic;
  if (!topic) return null;
  return currentWaypoint(topic, topicDisplayName(topic, t), t("All complete"));
}

/**
 * Learning mode's lines above the transcript: what this conversation type is not; once an outline
 * exists, the way to start studying it; and the outline prompt for the
 * course on this path.
 */
export function LearningTranscriptLead({
  learning,
  messages,
  isStreaming,
}: {
  learning: LearningMode;
  messages: readonly MessageItem[];
  isStreaming: boolean;
}) {
  const { t } = useTranslation();
  const { topic, pathId, sessionMode } = learning;
  const total = topic?.map.counts.total ?? 0;
  const note = TYPE_NOTES[sessionMode];
  const outlineCourse = pathId ? courseOnPath(learning.courseView?.course, pathId) : null;
  const hasTeachingTurns = messages.some(
    (message) => message.role === "assistant" && Boolean(message.content?.trim()),
  );
  return (
    <>
      {note ? <p className="tm-learning-note">{t(note)}</p> : null}
      {sessionMode === "outline" && pathId && total > 0 ? (
        <div className="tm-learning-ready">
          <div className="min-w-0">
            <p className="tm-learning-ready-title">
              {t("Your outline is ready — {{count}} knowledge points", { count: total })}
            </p>
            <p className="tm-learning-ready-body">
              {t("Keep refining it here, or open a learning session to start working through it.")}
            </p>
          </div>
          <Link href={learningConversationRoute(pathId, "study")} className="tm-learning-ready-action">
            {t("Start learning")}
            <ArrowRight size={14} aria-hidden />
          </Link>
        </div>
      ) : null}
      {outlineCourse && topic && sessionMode !== "outline" ? (
        <CourseOutlinePrompt
          course={outlineCourse}
          moduleCount={topic.map.modules.length}
          hasTeachingTurns={hasTeachingTurns && !isStreaming}
          onEnterOutline={() => learning.changeMode("outline")}
        />
      ) : null}
    </>
  );
}

/** After the transcript: the outline type's course draft. */
export function LearningTranscriptTail({ learning }: { learning: LearningMode }) {
  const { topic, pathId, sessionMode, sessionId, isStreaming } = learning;
  if (sessionMode !== "outline" || !pathId || !topic || topic.map.counts.total <= 0) return null;
  return (
    <CourseDraftCard
      pathId={pathId}
      revision={topic.path_revision}
      sessionId={sessionId}
      streaming={isStreaming}
    />
  );
}

/**
 * Learning mode's section of the side panel: the course's outline with
 * progress and the conversation type, or a line saying the conversation is
 * not in a course yet.
 */
export function LearningPanel({
  learning,
  disabled,
  onClose,
}: {
  learning: LearningMode;
  /** A turn is running or the conversation is still opening. */
  disabled: boolean;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const waypoint = useLearningWaypoint(learning);
  const { topic } = learning;
  if (!learning.pathId) return <LearningPanelSection course={null} />;
  // A course path that does not load (removed, or a stale link).
  if (learning.topicError) {
    return (
      <p className="tm-learning-panel-empty" role="alert">
        {t("The learning map could not be loaded")}
      </p>
    );
  }
  // The course's map is still on its way.
  if (!topic || !waypoint) return null;
  return (
    <LearningPanelSection
      course={{
        mode: learning.sessionMode,
        onMode: learning.changeMode,
        modeDisabled: disabled || learning.modeBusy,
        progress: { done: topic.map.counts.mastered, total: topic.map.counts.total },
        outline: (
          <StudyOutline
            topic={topic}
            currentPointId={waypoint.id}
            justMasteredId={learning.celebration?.pointId ?? null}
            collapsed={false}
            onToggleCollapsed={onClose}
            bare
          />
        ),
      }}
    />
  );
}

/** The moment a knowledge point becomes mastered. */
export function LearningCelebration({ learning }: { learning: LearningMode }) {
  const { celebration } = learning;
  if (!celebration) return null;
  return <LevelUpCelebration key={celebration.key} onDone={learning.endCelebration} />;
}
