"use client";
// Modified by the Gradus project, 2026.

import { useUiLayout } from "@/hooks/useUiLayout";
import type { UiLayout } from "@/lib/ui-layout";
import { classicSlots } from "./classic";
import { modernSlots } from "./modern";
import { tmSlots } from "./tm";
import type { SidebarShellProps, UiLayoutSlots } from "./types";

const UI_LAYOUT_SLOTS: Record<UiLayout, UiLayoutSlots> = {
  tm: tmSlots,
  classic: classicSlots,
  modern: modernSlots,
};

function useSlots(): UiLayoutSlots {
  return UI_LAYOUT_SLOTS[useUiLayout()];
}

// Shared code renders these and never the variants' components directly.

export function LayoutSidebarShell(props: SidebarShellProps) {
  const { SidebarShell } = useSlots();
  return <SidebarShell {...props} />;
}

export function LayoutPageBar() {
  const { PageBar } = useSlots();
  return PageBar ? <PageBar /> : null;
}

export function LayoutLearningHome() {
  const { LearningHome } = useSlots();
  return <LearningHome />;
}

export function LayoutCourseDetail({ courseId }: { courseId: string }) {
  const { CourseDetail } = useSlots();
  return <CourseDetail courseId={courseId} />;
}

export function LayoutKnowledgePage() {
  const { KnowledgePage } = useSlots();
  return <KnowledgePage />;
}
