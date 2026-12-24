// MIT-licensed project file (not derived from DeepTutor sources).
import type { Course } from "@/lib/course-api";
import type { MasteryThresholds } from "@/lib/academic-api";
import type { CourseMap } from "@/lib/course-map-api";
import type { MapKnowledgePoint, MapModule, MasteryTopic, TopicSource } from "@/lib/learning-api";
import type { SessionSummary } from "@/lib/session-api";

import { isListed } from "../conversation-tree";

/**
 * What "My learning" and a course's page show about each course. Kept pure so it is tested without a DOM.
 *
 * - Only courses being learned are listed: an archived course and one still
 *   being planned are not.
 * - Progress is the share of the course's knowledge points mastered.
 * - The current section is the one holding the tutor's next step (unless that
 *   step is a review), else the first one not yet mastered.
 * - A course's last activity is its newest conversation, or the course's own
 *   date when it has none. Courses not touched for `IDLE_DAYS` fold away.
 */

export const IDLE_DAYS = 30;
const DAY_MS = 86_400_000;

/** Seconds or milliseconds since the epoch, as the APIs mix both. */
export function timeMs(value: number): number {
  return value < 1e12 ? value * 1000 : value;
}

export interface CourseSummary {
  course: Course;
  topic: MasteryTopic | null;
  /** 0–100, rounded down so a course is not shown done before it is. */
  percent: number;
  /** The section being learned; null before the outline exists or once it is all mastered. */
  current: string | null;
  /** Reviews due now, and what they are about. */
  due: number;
  dueTitles: string[];
  /** Epoch milliseconds. */
  lastActivity: number;
  /** The course's listed conversations, newest first. */
  sessions: SessionSummary[];
  idle: boolean;
}

/** A section's mastery as the outline shows it: 0 (not started) to 3 (mastered). */
export function moduleLevel(
  module: Pick<MapModule, "mastered" | "total" | "knowledge_points">,
  thresholds?: MasteryThresholds,
): 0 | 1 | 2 | 3 | null {
  if (!thresholds) return null;
  if (!module.total) return 0;
  const ratio = module.mastered / module.total;
  if (ratio >= thresholds.module_mastered_ratio) return 3;
  if (ratio >= thresholds.module_familiar_ratio) return 2;
  const started =
    module.mastered > thresholds.started_above ||
    module.knowledge_points.some(
      (point) => point.status !== "new" || point.mastery > thresholds.started_above,
    );
  return started ? 1 : 0;
}

/** One knowledge point's mastery on the same 0–3 scale the section uses. */
export function knowledgePointLevel(
  point: Pick<MapKnowledgePoint, "status" | "mastery">,
  thresholds?: MasteryThresholds,
): 0 | 1 | 2 | 3 | null {
  if (!thresholds) return null;
  if (point.status === "mastered") return 3;
  if (point.mastery >= thresholds.knowledge_point_familiar_min) return 2;
  if (point.status === "learning" || point.mastery > thresholds.started_above) return 1;
  return 0;
}

export function currentModule(topic: MasteryTopic | null): MapModule | null {
  const modules = [...(topic?.map.modules ?? [])].sort((a, b) => a.order - b.order);
  // A due review points back at a section already learned; where the course is, is its frontier.
  const next = topic?.next?.action === "review" ? "" : topic?.next?.knowledge_point_id;
  const holding = next ? modules.find((module) => module.knowledge_points.some((point) => point.id === next)) : undefined;
  return holding ?? modules.find((module) => module.mastered < module.total) ?? null;
}

export function coursePercent(topic: MasteryTopic | null): number {
  const counts = topic?.map.counts;
  if (!counts?.total) return 0;
  return Math.floor((counts.mastered / counts.total) * 100);
}

/** The course's books and files (the sources that count as course books). */
export function courseBooks(topic: MasteryTopic | null): TopicSource[] {
  return (topic?.sources ?? []).filter((source) => source.kind === "book" || source.kind === "file");
}

const newestFirst = (a: SessionSummary, b: SessionSummary) => timeMs(b.updated_at) - timeMs(a.updated_at);

/** The listed conversations of one course (as the sidebar files them), newest first. */
export function courseSessions(
  courseId: string,
  map: CourseMap,
  sessions: readonly SessionSummary[],
): SessionSummary[] {
  return sessions
    .filter((session) => isListed(session) && map.sessions[session.session_id]?.course_id === courseId)
    .sort(newestFirst);
}

/**
 * A conversation that actually teaches this course, not the one that planned it.
 *
 * Planning is the outline mode; study and review are the learning modes. A course may also hold
 * ordinary conversations filed into it by hand, which are not what "continue learning" resumes.
 * Mastery conversations written before modes existed have no mode, so their workspace/capability
 * is the fallback; the planning conversation explicitly records `outline` and is never resumed.
 */
export function isLearningSession(session: SessionSummary): boolean {
  const preferences = session.preferences ?? {};
  const mode = String(preferences.mastery_session_mode ?? "").trim().toLowerCase();
  if (mode === "outline") return false;
  if (mode === "study" || mode === "review") return true;
  return (
    preferences.workspace_mode === "mastery_path" &&
    preferences.capability === "tm_mastery"
  );
}

/** The course's newest learning conversation; `sessions` is already newest first. */
export function latestLearningSession(
  sessions: readonly SessionSummary[],
): SessionSummary | null {
  return sessions.find(isLearningSession) ?? null;
}

export function summarizeCourse(
  course: Course,
  topic: MasteryTopic | null,
  map: CourseMap,
  sessions: readonly SessionSummary[],
  now: number,
): CourseSummary {
  const own = courseSessions(course.course_id, map, sessions);
  const dueReviews = (topic?.reviews ?? []).filter((review) => review.due);
  const lastActivity = own.length ? timeMs(own[0].updated_at) : timeMs(course.updated_at);
  return {
    course,
    topic,
    percent: coursePercent(topic),
    current: currentModule(topic)?.name ?? null,
    due: dueReviews.length,
    dueTitles: dueReviews.map((review) => review.knowledge_point_name).filter(Boolean),
    lastActivity,
    sessions: own,
    idle: now - lastActivity > IDLE_DAYS * DAY_MS,
  };
}

/** A course being learned: active, its outline confirmed. */
export function isLearning(course: Course): boolean {
  return course.status === "active" && course.path_status === "final";
}

/** The courses "My learning" lists, last studied first, split into recent and idle. */
export function summarizeCourses({
  courses,
  topics,
  map,
  sessions,
  now,
}: {
  courses: readonly Course[];
  topics: readonly MasteryTopic[];
  map: CourseMap;
  sessions: readonly SessionSummary[];
  now: number;
}): { recent: CourseSummary[]; idle: CourseSummary[] } {
  const byPath = new Map(topics.map((topic) => [topic.path_id, topic]));
  const all = courses
    .filter(isLearning)
    .map((course) => summarizeCourse(course, byPath.get(course.path_id) ?? null, map, sessions, now))
    .sort((a, b) => b.lastActivity - a.lastActivity || a.course.canonical_name.localeCompare(b.course.canonical_name));
  return { recent: all.filter((item) => !item.idle), idle: all.filter((item) => item.idle) };
}
