// Modified by the Gradus project, 2026.
import dynamic from "next/dynamic";
import type { UiLayoutSlots } from "../types";

/** The dt-exp redesign. Its components live where they always have. */
export const modernSlots: UiLayoutSlots = {
  SidebarShell: dynamic(() =>
    import("@/components/sidebar/SidebarShell").then((module) => module.SidebarShell),
  ),
  PageBar: dynamic(() => import("@/components/sidebar/PageBar").then((module) => module.PageBar)),
  LearningHome: dynamic(() =>
    import("@/components/learning/LearningDashboard").then((module) => module.LearningDashboard),
  ),
  CourseDetail: dynamic(() =>
    import("@/components/learning/CourseDetailRedirect").then((module) => module.CourseDetailRedirect),
  ),
  KnowledgePage: dynamic(() => import("@/components/knowledge/KnowledgePage")),
};
