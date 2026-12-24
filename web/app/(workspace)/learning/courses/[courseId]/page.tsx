// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useParams } from "next/navigation";

import { LayoutCourseDetail } from "@/features/ui-layout/slots";

export default function CoursePage() {
  const params = useParams<{ courseId: string }>();
  const raw = String(params?.courseId ?? "");
  let courseId = "";
  try {
    courseId = decodeURIComponent(raw);
  } catch {
    // A malformed address names no course: the page says it was not found.
  }
  return <LayoutCourseDetail courseId={courseId} />;
}
