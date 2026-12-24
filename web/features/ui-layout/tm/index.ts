// MIT-licensed project file (not derived from DeepTutor sources).
import dynamic from "next/dynamic";
import type { UiLayoutSlots } from "../types";
import { TmPageBar } from "./TmPageBar";
import { TmSidebarShell } from "./TmSidebarShell";

/**
 * Gradus: the default layout. Its own shell and top bar, "My learning"
 * and a course's page.
 */
export const tmSlots: UiLayoutSlots = {
  SidebarShell: TmSidebarShell,
  PageBar: TmPageBar,
  LearningHome: dynamic(() => import("./learning/TmLearningHome").then((module) => module.TmLearningHome)),
  CourseDetail: dynamic(() => import("./learning/TmCourseDetail").then((module) => module.TmCourseDetail)),
  KnowledgePage: dynamic(() =>
    import("./knowledge/TmKnowledgePage").then((module) => module.TmKnowledgePage),
  ),
};
