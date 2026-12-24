// Modified by the Gradus project, 2026.
import dynamic from "next/dynamic";
import type { UiLayoutSlots } from "../types";

/**
 * The UI as it ships on dev, frozen. Every file in this folder is a snapshot;
 * fixes that must reach classic users go into the shared code it renders.
 */
export const classicSlots: UiLayoutSlots = {
  SidebarShell: dynamic(() =>
    import("./ClassicSidebarShell").then((module) => module.ClassicSidebarShell),
  ),
  PageBar: null,
  LearningHome: dynamic(() =>
    import("./ClassicLearningDashboard").then((module) => module.ClassicLearningDashboard),
  ),
  CourseDetail: dynamic(() =>
    import("@/components/learning/CourseDetailRedirect").then((module) => module.CourseDetailRedirect),
  ),
  KnowledgePage: dynamic(() => import("@/components/knowledge/KnowledgePage")),
};
