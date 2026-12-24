// MIT-licensed project file (not derived from DeepTutor sources).
import type { CourseMap, CourseMapCourse } from "@/lib/course-map-api";
import type { SessionSummary } from "@/lib/session-api";

/**
 * How the sidebar files conversations: pinned ones on top, then one folder
 * per course, then the rest by day. Kept pure so it is tested without a DOM.
 *
 * - A conversation appears once. Pinned wins over its course.
 * - Archived conversations, side threads and note-page conversations are not
 *   listed (they live in Settings › Archive, beside their parent, and on
 *   their note page).
 * - An archived course takes its conversations with it.
 */

export type DayBucket = "today" | "yesterday" | "week" | "month" | "earlier";

export const DAY_BUCKETS: readonly DayBucket[] = ["today", "yesterday", "week", "month", "earlier"];

export interface CourseFolder {
  course: CourseMapCourse;
  sessions: SessionSummary[];
  /** The course is being planned (no confirmed outline yet). */
  planning: boolean;
}

export interface ConversationTree {
  pinned: SessionSummary[];
  courses: CourseFolder[];
  recent: { bucket: DayBucket; sessions: SessionSummary[] }[];
  /** Conversations in `recent`, for paging. */
  recentCount: number;
}

const DAY_MS = 86_400_000;

/** Seconds or milliseconds since the epoch, as the session API mixes both. */
function timeMs(value: number): number {
  return value < 1e12 ? value * 1000 : value;
}

export function dayBucket(updatedAt: number, now: Date): DayBucket {
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const at = timeMs(updatedAt);
  if (at >= startOfToday) return "today";
  if (at >= startOfToday - DAY_MS) return "yesterday";
  if (at >= startOfToday - 7 * DAY_MS) return "week";
  if (at >= startOfToday - 30 * DAY_MS) return "month";
  return "earlier";
}

export function isListed(session: SessionSummary): boolean {
  const preferences = session.preferences;
  return !preferences?.archived && !preferences?.parent_session_id;
}

const newestFirst = (a: SessionSummary, b: SessionSummary) => timeMs(b.updated_at) - timeMs(a.updated_at);

/**
 * Whether a conversation is an outline-planning session.
 */
export function isOutlineSession(session: SessionSummary): boolean {
  return String(session.preferences?.mastery_session_mode ?? "").trim().toLowerCase() === "outline";
}

/**
 * The most recent listed outline-mode conversation for a planning course, or null.
 * Matches by the course's mastery path id or its filing in the course map so pinned
 * or newly created outline conversations are still found.
 */
export function latestOutlineSession(
  course: Pick<CourseMapCourse, "course_id" | "path_id">,
  sessions: readonly SessionSummary[],
  map?: CourseMap,
): SessionSummary | null {
  let latest: SessionSummary | null = null;
  for (const session of sessions) {
    if (!isListed(session) || !isOutlineSession(session)) continue;
    const belongsToCourse =
      (Boolean(course.path_id) && session.preferences?.mastery_path_id === course.path_id) ||
      map?.sessions[session.session_id]?.course_id === course.course_id;
    if (!belongsToCourse) continue;
    if (!latest || timeMs(session.updated_at) > timeMs(latest.updated_at)) {
      latest = session;
    }
  }
  return latest;
}

export function buildConversationTree(
  sessions: readonly SessionSummary[],
  map: CourseMap,
  now: Date,
  recentLimit = Number.POSITIVE_INFINITY,
): ConversationTree {
  const courses = new Map(map.courses.map((course) => [course.course_id, course]));
  const pinned: SessionSummary[] = [];
  const byCourse = new Map<string, SessionSummary[]>();
  const loose: SessionSummary[] = [];

  for (const session of sessions) {
    if (!isListed(session)) continue;
    const course = courses.get(map.sessions[session.session_id]?.course_id ?? "");
    if (course?.status === "archived") continue;
    if (session.preferences?.pinned) pinned.push(session);
    else if (course) byCourse.set(course.course_id, [...(byCourse.get(course.course_id) ?? []), session]);
    else loose.push(session);
  }

  const folders: CourseFolder[] = map.courses
    .filter((course) => course.status !== "archived")
    .map((course) => ({
      course,
      sessions: (byCourse.get(course.course_id) ?? []).sort(newestFirst),
      planning: course.path_status !== "final",
    }))
    // The course last studied first; a course with no conversation by its own date.
    .sort(
      (a, b) =>
        timeMs(b.sessions[0]?.updated_at ?? b.course.updated_at) -
        timeMs(a.sessions[0]?.updated_at ?? a.course.updated_at),
    );

  loose.sort(newestFirst);
  const shown = loose.slice(0, recentLimit);
  const recent = DAY_BUCKETS.map((bucket) => ({
    bucket,
    sessions: shown.filter((session) => dayBucket(session.updated_at, now) === bucket),
  })).filter((group) => group.sessions.length > 0);

  return { pinned: pinned.sort(newestFirst), courses: folders, recent, recentCount: loose.length };
}
