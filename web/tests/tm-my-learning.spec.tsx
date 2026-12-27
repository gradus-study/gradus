// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Gradus "My learning", a course's page and the course archive: which courses are listed and how,
 * the course menu (rename, archive), archived courses and their conversations
 * under Archived, and the course chip of a conversation whose course was
 * archived.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/mock-academic-metadata";
import { ACADEMIC_METADATA } from "./fixtures/academic-metadata";

import type { Course, CourseSessionView } from "@/lib/course-api";
import type { CourseMap } from "@/lib/course-map-api";
import type { MapModule, MasteryTopic } from "@/lib/learning-api";
import type { SessionSummary } from "@/lib/session-api";
import { invalidateClientCache } from "@/lib/client-cache";
import { subscribeNotifications, type Notification } from "@/lib/notifications";
import { consumePendingPrompt } from "@/lib/pending-prompt";
import {
  courseSessions,
  currentModule,
  latestLearningSession,
  moduleLevel,
  summarizeCourses,
} from "@/features/ui-layout/tm/learning/my-learning";
import { initI18n } from "@/i18n/init";
import { readPracticeCount, savePracticeCount } from "@/lib/practice-count";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";

const api = vi.hoisted(() => ({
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
}));

vi.mock("next/navigation", () => ({
  usePathname: () => "/learning",
  useRouter: () => ({ push: api.push, replace: api.replace }),
  useParams: () => ({ courseId: api.courseParam }),
}));

const { TmLearningHome } = await import("@/features/ui-layout/tm/learning/TmLearningHome");
const { TmCourseDetail } = await import("@/features/ui-layout/tm/learning/TmCourseDetail");
const { ArchivedCourses, loadArchivedCourses } = await import("@/features/settings/sections/ArchivedCourses");
const { CourseChip } = await import("@/features/ui-layout/tm/course/CourseChip");
const { default: CoursePage } = await import("@/app/(workspace)/learning/courses/[courseId]/page");

initI18n("en");

const NOW = Date.UTC(2026, 10, 16, 12);
const DAY = 86_400;
const at = (daysAgo: number) => NOW / 1000 - daysAgo * DAY;

function course(id: string, name: string, extra: Partial<Course> = {}): Course {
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

function chat(id: string, title: string, daysAgo: number, preferences: SessionSummary["preferences"] = {}): SessionSummary {
  return { id, session_id: id, title, created_at: at(daysAgo), updated_at: at(daysAgo), message_count: 2, last_message: "", preferences };
}

function module(id: string, name: string, order: number, mastered: number, total: number, points: string[] = []): MapModule {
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

function topic(pathId: string, modules: MapModule[], extra: { next?: string; due?: string[]; books?: string[] } = {}): MasteryTopic {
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

const filed = (courseId: string) => ({ course_id: courseId, path_id: `p_${courseId}`, folder_id: null });

let fetchCalls: RecordedFetch[] = [];
let notifications: Notification[] = [];
let unsubscribeNotifications: (() => void) | null = null;

beforeEach(() => {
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
});

afterEach(() => {
  unsubscribeNotifications?.();
  unsubscribeNotifications = null;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("my learning model", () => {
  it("lists courses being learned, last studied first, and folds away those left for a month", () => {
    const { recent, idle } = summarizeCourses({ courses: [...api.courses, ...api.archived], topics: api.topics, map: api.map, sessions: api.sessions, now: NOW });
    expect(recent.map((item) => item.course.canonical_name)).toEqual(["Calculus"]);
    expect(idle.map((item) => item.course.canonical_name)).toEqual(["Statistics"]);
    const [calc] = recent;
    expect(calc.percent).toBe(41); // 5 of 12, rounded down
    expect(calc.current).toBe("Derivatives");
    expect(calc.due).toBe(2);
    // Its own conversations, newest first; one archived on its own is not among them.
    expect(calc.sessions.map((session) => session.session_id)).toEqual(["s1", "s2"]);
  });

  it("finds the section being learned and rates each section's mastery", () => {
    const modules = [module("a", "A", 1, 2, 2), module("b", "B", 2, 1, 3), module("c", "C", 3, 0, 3)];
    expect(currentModule(topic("p", modules))?.name).toBe("B");
    expect(currentModule(topic("p", [module("a", "A", 1, 2, 2)]))).toBeNull();
    // A review due on a learned section does not move "current" back to it.
    const reviewing = topic("p", [module("a", "A", 1, 1, 1, ["ka"]), module("b", "B", 2, 0, 1, ["kb"])], { next: "ka" });
    reviewing.next.action = "review";
    expect(currentModule(reviewing)?.name).toBe("B");
    const thresholds = ACADEMIC_METADATA.mastery_thresholds;
    expect(modules.map((item) => moduleLevel(item, thresholds))).toEqual([3, 1, 0]);
    expect(moduleLevel(module("d", "D", 4, 2, 4), thresholds)).toBe(2);
  });

  it("files a course's conversations as the sidebar does", () => {
    expect(courseSessions("linalg", api.map, api.sessions).map((session) => session.title)).toEqual(["Eigenvalues", "Rank"]);
  });

  it("picks a learning conversation, never the outline that planned the course", () => {
    const outline = chat("plan", "Plan", 0, {
      workspace_mode: "mastery_path",
      capability: "tm_mastery",
      mastery_session_mode: "outline",
    });
    const study = chat("study", "Study", 2, { mastery_session_mode: "study" });
    const review = chat("review", "Review", 1, { mastery_session_mode: "review" });
    expect(latestLearningSession([outline, review, study])?.session_id).toBe("review");
    expect(latestLearningSession([outline])).toBeNull();
    // An ordinary chat filed into the course is not a learning conversation.
    expect(latestLearningSession([chat("loose", "Loose", 0)])).toBeNull();
  });
});

describe("My learning page", () => {
  it("shows each course on one line and opens its page; the badge starts its review", async () => {
    render(<TmLearningHome />);
    const link = await screen.findByRole("link", { name: /Calculus/ });
    expect(link.getAttribute("href")).toBe("/learning/courses/calc");
    const row = link.closest("li")!;
    expect(within(row).getByText("41%")).toBeTruthy();
    expect(within(row).getByText("Now: Derivatives")).toBeTruthy();
    expect(await within(row).findByText("Mathematics")).toBeTruthy();
    // Planning and archived courses are not listed.
    expect(screen.queryByText("Physiology")).toBeNull();
    expect(screen.queryByText("Linear algebra")).toBeNull();
    // An idle course waits behind its toggle.
    expect(screen.queryByRole("link", { name: /Statistics/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Not studied lately (1)" }));
    expect(screen.getByRole("link", { name: /Statistics/ })).toBeTruthy();

    fireEvent.click(within(row).getByRole("button", { name: "Review Calculus: 2" }));
    expect(consumePendingPrompt("mastery_opening")).toContain("Chain rule");
    expect(api.push).toHaveBeenCalledWith("/chat?mode=learning&path=p_calc&kind=review");
  });

  it("continues the course studied last in its newest conversation; reviews start only from the badges", async () => {
    render(<TmLearningHome />);
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    await waitFor(() => expect(api.push).toHaveBeenCalledWith("/chat/s1"));
    expect(
      fetchCalls.some((call) => call.method === "POST" && /\/api\/courses\/[^/]+\/sessions$/.test(call.pathname)),
    ).toBe(false);
    // The only review buttons are the course rows' badges.
    expect(screen.getAllByRole("button", { name: /^Review / }).every((button) => button.closest(".tm-lrow"))).toBe(true);
    expect(screen.queryByText("Start review")).toBeNull();
  });

  it("skips the planning conversation when a newer outline sits above the study one", async () => {
    const outline = chat("plan", "Planning Calculus", 0, {
      workspace_mode: "mastery_path",
      capability: "tm_mastery",
      mastery_session_mode: "outline",
    });
    api.sessions = [outline, ...api.sessions];
    api.map = { ...api.map, sessions: { ...api.map.sessions, plan: filed("calc") } };

    render(<TmLearningHome />);
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));

    await waitFor(() => expect(api.push).toHaveBeenCalledWith("/chat/s1"));
    expect(api.push).not.toHaveBeenCalledWith("/chat/plan");
    expect(
      fetchCalls.some((call) => call.method === "POST" && /\/api\/courses\/[^/]+\/sessions$/.test(call.pathname)),
    ).toBe(false);
  });

  it("creates a bound study conversation when the course has only a planning conversation", async () => {
    const outline = chat("plan", "Planning Calculus", 0, {
      workspace_mode: "mastery_path",
      capability: "tm_mastery",
      mastery_session_mode: "outline",
    });
    api.sessions = [outline];
    api.map = { courses: [], sessions: { plan: filed("calc") } };

    render(<TmLearningHome />);
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));

    await waitFor(() =>
      expect(
        fetchCalls.some((call) => call.method === "POST" && call.pathname === "/api/courses/calc/sessions"),
      ).toBe(true),
    );
    await waitFor(() => expect(api.push).toHaveBeenCalledWith("/chat/new-study"));
    expect(api.push).not.toHaveBeenCalledWith("/chat/plan");
  });

  it("asks for a single course conversation when Continue is pressed twice", async () => {
    const outline = chat("plan", "Planning Calculus", 0, {
      workspace_mode: "mastery_path",
      capability: "tm_mastery",
      mastery_session_mode: "outline",
    });
    api.sessions = [outline];
    api.map = { courses: [], sessions: { plan: filed("calc") } };
    let release!: (value: Response) => void;
    api.createLearningSessionResponse = () =>
      new Promise<Response>((resolve) => {
        release = resolve;
      });

    render(<TmLearningHome />);
    const button = await screen.findByRole("button", { name: "Continue" });
    fireEvent.click(button);
    fireEvent.click(button);

    await waitFor(() =>
      expect(
        fetchCalls.filter((call) => call.method === "POST" && call.pathname === "/api/courses/calc/sessions"),
      ).toHaveLength(1),
    );
    await act(async () => {
      release(
        jsonResponse({
          session: { id: "new-study", session_id: "new-study", title: "", created_at: 0, updated_at: 0 },
          binding: { binding_id: "b-new", state: "bound", course_id: "calc" },
        }),
      );
    });
    await waitFor(() => expect(api.push).toHaveBeenCalledWith("/chat/new-study"));
  });

  it("says so when there is no course yet", async () => {
    api.courses = [];
    render(<TmLearningHome />);
    expect(await screen.findByText("No courses yet.")).toBeTruthy();
    expect(screen.queryByText("Today")).toBeNull();
  });
});

describe("course page", () => {
  it("loads a course with removed generated material while keeping textbook links", async () => {
    api.topics[0].sources.push({
      ...api.topics[0].sources[0],
      id: "legacy-generated",
      kind: "book",
      source_id: "bk_deleted",
      label: "Old generated material",
      available: false,
    });
    render(<TmCourseDetail courseId="calc" />);
    fireEvent.click(await screen.findByRole("tab", { name: /Books/ }));
    expect(screen.getByText("Removed material")).toBeTruthy();
    expect(screen.getByText("Old generated material")).toBeTruthy();
    expect(screen.queryByRole("link", { name: /Old generated material/ })).toBeNull();
    expect(screen.getByRole("link", { name: /Thomas' Calculus/ }).getAttribute("href"))
      .toBe("/knowledge-bases/Calculus%20shelf");
  });

  it("shows progress, the outline with the current section, and the course's conversations, books and reviews", async () => {
    render(<TmCourseDetail courseId="calc" />);
    expect(await screen.findByRole("heading", { level: 1, name: /Calculus/ })).toBeTruthy();
    expect(screen.getByRole("progressbar", { name: "Course progress" }).getAttribute("aria-valuenow")).toBe("41");
    const current = screen.getByText("Current").closest("li")!;
    expect(within(current).getByText("Derivatives")).toBeTruthy();
    expect(screen.getAllByRole("img", { name: "Mastery 3/3" })).toHaveLength(1);

    const chats = screen.getByRole("tabpanel");
    expect(within(chats).getByRole("link", { name: /Limits/ }).getAttribute("href")).toBe("/chat/s1");
    expect(within(chats).queryByText("Archived on its own")).toBeNull();

    fireEvent.click(screen.getByRole("tab", { name: /Books/ }));
    expect(screen.getByRole("link", { name: /Thomas' Calculus/ }).getAttribute("href")).toBe("/knowledge-bases/Calculus%20shelf");

    fireEvent.click(screen.getByRole("tab", { name: /Practice/ }));
    expect(screen.getByText("Due for review: 2")).toBeTruthy();
    expect(screen.getByText("Limit laws")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Start learning" }));
    expect(api.push).toHaveBeenCalledWith("/chat?mode=learning&path=p_calc");
  });

  it("archives the course from its menu, says where it went and returns to My learning", async () => {
    render(<TmCourseDetail courseId="calc" />);
    fireEvent.click(await screen.findByRole("button", { name: "Course options: Calculus" }));
    // No "adjust learning plan" until the backend can reopen a plan.
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual(["Rename", "Archive course"]);
    await act(async () => fireEvent.click(screen.getByRole("menuitem", { name: "Archive course" })));
    expect(
      fetchCalls.some((call) => call.method === "POST" && call.pathname === "/api/courses/calc/archive"),
    ).toBe(true);
    expect(notifications).toContainEqual(
      expect.objectContaining({ message: expect.stringContaining("Calculus"), tone: "success" }),
    );
    expect(api.replace).toHaveBeenCalledWith("/learning");
  });

  it("moves between course tabs with the arrows, Home and End", async () => {
    render(<TmCourseDetail courseId="calc" />);
    const chats = await screen.findByRole("tab", { name: /Conversations/ });
    const books = screen.getByRole("tab", { name: /Books/ });
    const practice = screen.getByRole("tab", { name: /Practice/ });
    chats.focus();

    fireEvent.keyDown(chats, { key: "ArrowRight" });
    expect(books).toHaveFocus();
    fireEvent.keyDown(books, { key: "End" });
    expect(practice).toHaveFocus();
    fireEvent.keyDown(practice, { key: "Home" });
    expect(chats).toHaveFocus();
    fireEvent.keyDown(chats, { key: "ArrowLeft" });
    expect(practice).toHaveFocus();
  });

  it("practises a chapter from the practice tab: count first, then cards in the main area", async () => {
    savePracticeCount("chapter", 3);
    api.notebookEntries = {
      items: [
        { id: 41, created_at: 20 },
        { id: 42, created_at: 10 },
      ],
      total: 2,
    };
    api.practiceQuestion = {
      entry: {
        id: 41,
        session_id: "lesson",
        session_title: "Lesson",
        turn_id: "",
        question_id: "q41",
        question: "Differentiate x squared.",
        question_type: "single_choice",
        options: { A: "2x", B: "x" },
        correct_answer: "A",
        explanation: "The power rule.",
        difficulty: "",
        user_answer: "",
        source: "mastery_path",
        material_id: "",
        material_title: "",
        section_id: "",
        section_title: "",
        score_trend: "new",
        is_correct: false,
        resolved: false,
        bookmarked: false,
        followup_session_id: "",
        created_at: 20,
        updated_at: 20,
      },
      state: { version: 0, review_count: 0, is_mistake: false, due_at: null },
    };

    render(<TmCourseDetail courseId="calc" />);
    fireEvent.click(await screen.findByRole("tab", { name: /Practice/ }));

    // The outline has no per-section practice shortcut; the chapter row is the way in.
    expect(screen.queryByRole("button", { name: /practice this section/i })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Derivatives" }));

    const dialog = await screen.findByRole("dialog", { name: "Derivatives" });
    expect(within(dialog).getByLabelText("Number of questions")).toHaveValue(3);
    fireEvent.change(within(dialog).getByLabelText("Number of questions"), { target: { value: "7" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Start practice" }));

    // The count reaches the bank read, and the recalled preference is written only now.
    await waitFor(() =>
      expect(
        fetchCalls.some(
          (call) =>
            call.method === "GET" &&
            call.pathname === "/api/question-notebook/entries" &&
            call.searchParams.get("mastery_path_id") === "p_calc" &&
            call.searchParams.get("knowledge_point_id") === "k2" &&
            call.searchParams.get("limit") === "7",
        ),
      ).toBe(true),
    );
    expect(readPracticeCount("chapter")).toBe(7);
    expect(await screen.findByText("Differentiate x squared.")).toBeTruthy();
    expect(screen.getByText("2 remaining")).toBeTruthy();
    // Review stays in the main area: the sheet has closed and nothing is modal.
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("renames the course against the revision it shows", async () => {
    render(<TmCourseDetail courseId="calc" />);
    fireEvent.click(await screen.findByRole("button", { name: "Course options: Calculus" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Rename" }));
    const input = await screen.findByRole("textbox", { name: "Course name" });
    fireEvent.change(input, { target: { value: "Calculus I" } });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: "Save" })));
    const renameCall = fetchCalls.find(
      (call) => call.method === "PATCH" && call.pathname === "/api/courses/calc",
    );
    expect(renameCall?.json()).toEqual({ revision: 3, canonical_name: "Calculus I" });
  });

  it("says a malformed address names no course", async () => {
    api.courseParam = "%E0%A4%A";
    render(<CoursePage />);
    expect(await screen.findByText("This course could not be found.")).toBeTruthy();
  });

  it("does not show an archived course: back to My learning", async () => {
    render(<TmCourseDetail courseId="linalg" />);
    await waitFor(() => expect(api.replace).toHaveBeenCalledWith("/learning"));
    expect(notifications).toContainEqual(
      expect.objectContaining({ message: expect.stringContaining("Linear algebra") }),
    );
  });
});

describe("archived courses", () => {
  it("lists each archived course with its conversations; one opens, the course restores", async () => {
    const open = vi.fn();
    const changed = vi.fn();
    render(<ArchivedCourses data={await loadArchivedCourses()} sessions={api.sessions} onOpen={open} onChanged={changed} />);
    const group = (await screen.findByText("Linear algebra")).closest("div.rounded-xl") as HTMLElement;
    expect(within(group).getByText("Mathematics · Conversations: 2")).toBeTruthy();
    fireEvent.click(within(group).getByRole("button", { name: /Eigenvalues/ }));
    expect(open).toHaveBeenCalledWith("s4");
    await act(async () => fireEvent.click(within(group).getByRole("button", { name: "Restore course" })));
    expect(
      fetchCalls.some((call) => call.method === "POST" && call.pathname === "/api/courses/linalg/restore"),
    ).toBe(true);
    expect(changed).toHaveBeenCalled();
  });

  it("shows nothing when no course is archived", async () => {
    api.archived = [];
    const { container } = render(
      <ArchivedCourses data={await loadArchivedCourses()} sessions={api.sessions} onOpen={vi.fn()} onChanged={vi.fn()} />,
    );
    expect(container.textContent).toBe("");
  });
});

it("a conversation whose course was archived still names it, marked archived", async () => {
  const linalg = api.archived[0];
  api.view = {
    binding: {
      binding_id: "b1", session_id: "s4", course_id: "linalg", state: "bound", source: "user", confirmed: true,
      origin_turn_id: "", created_at: 0, resolved_at: 0, ended_at: null,
    },
    course: linalg,
    proposals: [],
  };
  render(<CourseChip sessionId="s4" />);
  const chip = await screen.findByRole("button", { name: "Course: Linear algebra (archived)" });
  expect(within(chip).getByText("Archived")).toBeTruthy();
});
