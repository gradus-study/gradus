// MIT-licensed project file (not derived from DeepTutor sources).
import { apiFetch, apiUrl } from "@/core/http/client";

/**
 * The sidebar's conversation → course map (`GET /api/courses/session-map`).
 *
 * One request returns the learner's courses and, for each conversation that
 * belongs to one, its course, path and folder. Folders do not exist yet, so
 * `folder_id` is always null.
 */

export interface CourseMapCourse {
  course_id: string;
  name: string;
  discipline: string;
  path_id: string;
  /** "draft" | "designing" | "final" */
  path_status: string;
  /** "active" | "archived" */
  status: string;
  updated_at: number;
}

export interface CourseMapEntry {
  course_id: string;
  path_id: string;
  folder_id: string | null;
}

export interface CourseMap {
  courses: CourseMapCourse[];
  sessions: Record<string, CourseMapEntry>;
}

export const EMPTY_COURSE_MAP: CourseMap = { courses: [], sessions: {} };

export async function fetchCourseMap(signal?: AbortSignal): Promise<CourseMap> {
  const response = await apiFetch(apiUrl("/api/courses/session-map"), {
    cache: "no-store",
    signal,
  });
  // An account whose policy does not open courses has none to show.
  if (response.status === 403) return EMPTY_COURSE_MAP;
  if (!response.ok) throw new Error(`Request failed: ${response.status}`);
  const data = (await response.json()) as Partial<CourseMap>;
  return {
    courses: Array.isArray(data.courses) ? data.courses : [],
    sessions: data.sessions && typeof data.sessions === "object" ? data.sessions : {},
  };
}
