// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useState } from "react";
import { useRouter } from "next/navigation";
import { useTranslation } from "react-i18next";

import {
  announceCoursesChanged,
  createCourseTopic,
  isCourseApiError,
  type Course,
} from "@/lib/course-api";
import type { MasteryTopic, TopicSourceInput } from "@/lib/learning-api";
import {
  MASTERY_OPENING_SCOPE,
  learningConversationRoute,
  masteryOpeningMessage,
} from "@/lib/mastery-mode";
import { setPendingPrompt } from "@/lib/pending-prompt";
import { courseErrorMessage } from "@/components/chat/home/CourseCreateForm";

export const COURSE_NAME_LIMIT = 80;

/**
 * A course name the learner did not type: the opening clause of their goal,
 * cut to the course-name limit. It stays renameable afterwards.
 */
export function provisionalCourseName(goal: string): string {
  const head = goal.trim().split(/[\n。.!?！？;；]/, 1)[0]?.trim() ?? "";
  return head.length <= COURSE_NAME_LIMIT
    ? head
    : `${head.slice(0, COURSE_NAME_LIMIT - 1).trimEnd()}…`;
}

/**
 * The form state and the submission behind every course-creation dialog:
 * the old page's wizard and the Gradus shell's dialog ask the
 * same questions and create the course the same way, so both hold this one
 * hook instead of keeping two copies of the rules. The components own only
 * their layout; validation, the provisional name, the duplicate-course
 * outcome and the learner-facing error text are decided here.
 */
export function useCourseCreation({
  onCreated,
}: {
  onCreated: (topic: MasteryTopic) => void;
}) {
  const { t } = useTranslation();
  const [name, setName] = useState("");
  const [discipline, setDiscipline] = useState("");
  const [disciplineSub, setDisciplineSub] = useState("");
  const [goal, setGoal] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [existingCourse, setExistingCourse] = useState<Course | null>(null);
  const ready = Boolean(discipline && goal.trim());

  const submit = useCallback(async () => {
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    setExistingCourse(null);
    try {
      const sources: TopicSourceInput[] = [
        { kind: "goal", label: t("Learning goal"), excerpt: goal.trim() },
      ];
      const canonicalName = name.trim() || provisionalCourseName(goal);
      const topic = await createCourseTopic({
        goal: goal.trim(),
        sources,
        // No outline yet: the planning conversation designs it with the tutor.
        modules: [],
        course: {
          discipline,
          ...(discipline === "medical" && disciplineSub
            ? { discipline_sub: disciplineSub }
            : {}),
          canonical_name: canonicalName,
        },
      });
      // The shell's course folders and "My learning" read the courses again:
      // the new course appears there, marked as being planned.
      announceCoursesChanged();
      onCreated(topic);
    } catch (reason) {
      if (isCourseApiError(reason) && reason.existing) {
        setExistingCourse(reason.existing);
      }
      // Never the backend's raw text (a 422's detail is a field-error array).
      setError(
        isCourseApiError(reason)
          ? courseErrorMessage(t, reason)
          : t("Creation failed. Please retry."),
      );
    } finally {
      setBusy(false);
    }
  }, [busy, ready, t, goal, name, discipline, disciplineSub, onCreated]);

  return {
    name,
    setName,
    discipline,
    setDiscipline,
    disciplineSub,
    setDisciplineSub,
    goal,
    setGoal,
    busy,
    error,
    /** The course a `course_exists` rejection collided with. */
    existingCourse,
    ready,
    submit,
  };
}

/**
 * Where a created course goes next: straight into its outline planning
 * conversation, in learning mode. The button the learner pressed is the
 * request, so the conversation opens by sending it (as the old wizard does).
 */
export function useCoursePlanningHandoff(): (topic: Pick<MasteryTopic, "path_id">) => void {
  const router = useRouter();
  const { t } = useTranslation();
  return useCallback(
    // The sidebar's planning row knows only the path it must continue.
    (topic: Pick<MasteryTopic, "path_id">) => {
      setPendingPrompt(masteryOpeningMessage("outline", t), MASTERY_OPENING_SCOPE);
      router.push(learningConversationRoute(topic.path_id, "outline"));
    },
    [router, t],
  );
}
