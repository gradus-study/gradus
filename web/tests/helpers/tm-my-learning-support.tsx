// MIT-licensed project file (not derived from DeepTutor sources).
/** Courses, learning topics, conversations, and server responses for the My learning and course page tests. */
import type { Course, CourseSessionView } from "@/lib/course-api";
import type { CourseMap } from "@/lib/course-map-api";
import type { MapModule, MasteryTopic } from "@/lib/learning-api";
import type { SessionSummary } from "@/lib/session-api";
import { invalidateClientCache } from "@/core/client-cache";
import { subscribeNotifications, type Notification } from "@/lib/notifications";
import { initI18n } from "@/i18n/init";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";
import { vi } from "vitest";

export const api = {
  courses: [] as Course[],
  archived: [] as Course[],
  map: { courses: [], sessions: {} } as CourseMap,
  sessions: [] as SessionSummary[],
  topics: [] as MasteryTopic[],
  view: null as CourseSessionView | null,
  push: vi.fn(),
  replace: vi.fn(),
  courseParam: "",
  createLearningSessionResponse: null as (() => Promise<Response> | Response) | null,
  notebookEntries: { items: [] as unknown[], total: 0 },
  practiceQuestion: null as unknown,
};

export const NOW = Date.UTC(2026, 10, 16, 12);
export const DAY = 86_400;
export const at = (daysAgo: number) => NOW / 1000 - daysAgo * DAY;

export function course(id: string, name: string, extra: Partial<Course> = {}): Course {
  return {
    course_id: id,
    discipline: "math",
    discipline_sub: "",
    canonical_name: name,
    aliases: [],
    path_id: `p_${id}`,
    path_status: "final",
    kind: "multi_book",
    books: [],
    status: "active",
    origin: "user_create",
    revision: 3,
    created_at: at(60),
    updated_at: at(60),
    outline_prompted_at: null,
    ...extra,
  };
}

export function chat(id: string, title: string, daysAgo: number, preferences: SessionSummary["preferences"] = {}): SessionSummary {
  return { id, session_id: id, title, created_at: at(daysAgo), updated_at: at(daysAgo), message_count: 2, last_message: "", preferences };
}

export function module(id: string, name: string, order: number, mastered: number, total: number, points: string[] = []): MapModule {
  return {
    id,
    name,
    objective: "",
    order,
    mastered,
    total,
    knowledge_points: points.map((point) => ({
      id: point,
      name: point,
      type: "concept",
      prerequisite_ids: [],
      topic_source_ids: [],
      status: "new",
      mastery: 0,
      mastery_source: "",
      override_note: "",
    })),
  };
}

export function topic(pathId: string, modules: MapModule[], extra: { next?: string; due?: string[]; books?: string[] } = {}): MasteryTopic {
  const mastered = modules.reduce((sum, item) => sum + item.mastered, 0);
  const total = modules.reduce((sum, item) => sum + item.total, 0);
  return {
    path_id: pathId,
    name: pathId,
    metadata: { path_id: pathId, goal: "", description: "", emoji: "", map_seed: 0, status: "active", created_at: 0, updated_at: 0 },
    sources: (extra.books ?? []).map((label, index) => ({
      id: `src${index}`,
      kind: "file",
      source_id: label,
      label,
      excerpt: "",
      position: index,
      available: true,
      metadata: { kb_name: "Calculus shelf" },
      created_at: 0,
    })),
    path_revision: 1,
    next: { knowledge_point_id: extra.next ?? "" } as MasteryTopic["next"],
    map: { name: pathId, counts: { mastered, learning: 0, new: total - mastered, total }, due_reviews: 0, complete: false, modules },
    reviews: (extra.due ?? []).map((name, index) => ({ id: `r${index}`, knowledge_point_id: name, knowledge_point_name: name, due: true }) as MasteryTopic["reviews"][number]),
    learner_profile: null,
    session_count: 0,
    updated_at: 0,
  } as MasteryTopic;
}

export const filed = (courseId: string) => ({ course_id: courseId, path_id: `p_${courseId}`, folder_id: null });

export let fetchCalls: RecordedFetch[] = [];
export let notifications: Notification[] = [];
let unsubscribeNotifications: (() => void) | null = null;

export function setupMyLearningTest(): void {
  vi.spyOn(Date, "now").mockReturnValue(NOW);
  window.localStorage.clear();
  window.sessionStorage.clear();
  invalidateClientCache("sessions:");
  api.push.mockReset();
  api.replace.mockReset();
  api.courseParam = "";
  api.courses = [
    course("calc", "Calculus"),
    course("phys", "Physiology", { discipline: "medical", path_status: "designing" }),
    course("stats", "Statistics", { updated_at: at(90) }),
  ];
  api.archived = [course("linalg", "Linear algebra", { status: "archived" })];
  api.map = {
    courses: [],
    sessions: { s1: filed("calc"), s2: filed("calc"), s3: filed("calc"), s4: filed("linalg"), s5: filed("linalg") },
  };
  api.sessions = [
    chat("s1", "Limits", 1, {
      workspace_mode: "mastery_path",
      capability: "tm_mastery",
      mastery_session_mode: "study",
    }),
    chat("s2", "Derivatives", 3, {
      workspace_mode: "mastery_path",
      capability: "tm_mastery",
      mastery_session_mode: "study",
    }),
    chat("s3", "Archived on its own", 0, { archived: true }),
    chat("s4", "Eigenvalues", 20),
    chat("s5", "Rank", 25),
    chat("free", "Loose chat", 0),
  ];
  api.topics = [
    topic("p_calc", [module("m1", "Limits", 1, 4, 4, ["k1"]), module("m2", "Derivatives", 2, 1, 4, ["k2", "k3"]), module("m3", "Integrals", 3, 0, 4)], {
      next: "k3",
      due: ["Chain rule", "Limit laws"],
      books: ["Thomas' Calculus"],
    }),
    topic("p_stats", [module("s1", "Probability", 1, 0, 2)]),
  ];
  api.view = null;
  api.notebookEntries = { items: [], total: 0 };
  api.practiceQuestion = null;
  api.createLearningSessionResponse = () =>
    jsonResponse({
      session: { id: "new-study", session_id: "new-study", title: "", created_at: 0, updated_at: 0 },
      binding: { binding_id: "b-new", state: "bound", course_id: "calc" },
    });

  notifications = [];
  unsubscribeNotifications = subscribeNotifications((item) => notifications.push(item));

  ({ calls: fetchCalls } = stubFetch(async (req) => {
    if (req.pathname === "/api/courses" && req.method === "GET") {
      const status = req.searchParams.get("status") ?? "active";
      const courses =
        status === "archived"
          ? api.archived
          : status === ""
            ? [...api.courses, ...api.archived]
            : api.courses;
      return jsonResponse({ courses });
    }
    if (req.pathname === "/api/courses/session-map" && req.method === "GET") {
      return jsonResponse(api.map);
    }
    if (req.pathname.startsWith("/api/courses/sessions/") && req.method === "GET") {
      return jsonResponse(api.view ?? { binding: null, course: null, proposals: [] });
    }
    if (/^\/api\/courses\/[^/]+\/sessions$/.test(req.pathname) && req.method === "POST") {
      return api.createLearningSessionResponse
        ? await api.createLearningSessionResponse()
        : jsonResponse({});
    }
    if (/^\/api\/courses\/[^/]+\/(archive|restore)$/.test(req.pathname) && req.method === "POST") {
      return jsonResponse({});
    }
    if (/^\/api\/courses\/[^/]+$/.test(req.pathname) && req.method === "PATCH") {
      return jsonResponse({});
    }
    if (req.pathname === "/api/sessions" && req.method === "GET") {
      return jsonResponse({ sessions: api.sessions });
    }
    if (req.pathname === "/api/mastery-paths/topics" && req.method === "GET") {
      return jsonResponse({ topics: api.topics });
    }
    const topicMatch = req.pathname.match(/^\/api\/mastery-paths\/topics\/([^/]+)$/);
    if (topicMatch && req.method === "GET") {
      const pathId = decodeURIComponent(topicMatch[1]);
      const found = api.topics.find((item) => item.path_id === pathId);
      return found ? jsonResponse(found) : jsonResponse({ detail: "not found" }, 404);
    }
    if (req.pathname === "/api/question-notebook/entries" && req.method === "GET") {
      return jsonResponse(api.notebookEntries);
    }
    if (/^\/api\/question-notebook\/practice\/questions\/\d+$/.test(req.pathname) && req.method === "GET") {
      return jsonResponse(api.practiceQuestion);
    }
    return undefined;
  }));
}

export function cleanupMyLearningTest(): void {
  unsubscribeNotifications?.();
  unsubscribeNotifications = null;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
}

initI18n("en");
