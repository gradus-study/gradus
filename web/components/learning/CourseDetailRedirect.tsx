// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

import { listCourses } from "@/lib/course-api";
import { LEARNING_HUB, masteryTopicRoute } from "@/lib/learning-routes";

/**
 * A course's page in the layouts that have none of their own (classic,
 * modern): the course's learning path, where those layouts show a course.
 */
export function CourseDetailRedirect({ courseId }: { courseId: string }) {
  const router = useRouter();
  useEffect(() => {
    let alive = true;
    listCourses({ status: "" })
      .then(({ courses }) => courses.find((course) => course.course_id === courseId)?.path_id ?? "")
      .catch(() => "")
      .then((pathId) => {
        if (alive) router.replace(pathId ? masteryTopicRoute(pathId) : LEARNING_HUB);
      });
    return () => {
      alive = false;
    };
  }, [courseId, router]);
  return null;
}
