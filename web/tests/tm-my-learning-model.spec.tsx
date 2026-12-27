// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The learning model's course summaries, current sections, and conversation selection.
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import "./fixtures/academic-metadata-loaded";
import { ACADEMIC_METADATA } from "./fixtures/academic-metadata";

import {
  api,
  chat,
  cleanupMyLearningTest,
  module,
  NOW,
  setupMyLearningTest,
  topic,
} from "@/tests/helpers/tm-my-learning-support";
import {
  courseSessions,
  currentModule,
  latestLearningSession,
  moduleLevel,
  summarizeCourses,
} from "@/features/ui-layout/tm/learning/my-learning";

beforeEach(() => setupMyLearningTest());
afterEach(() => cleanupMyLearningTest());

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
