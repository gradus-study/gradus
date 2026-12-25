// MIT-licensed project file (not derived from DeepTutor sources).
export {
  currentProposal, extractCourseProposals, openProposals, proposalsWithOwner,
} from "@/core/turn/course-proposals";
export * from "@/core/turn/session-course";

/**
 * The one-time outline prompt shows for a draft path with no
 * modules, never prompted before, once teaching has happened.
 */
export function shouldPromptOutline({
  pathStatus,
  moduleCount,
  outlinePromptedAt,
  hasTeachingTurns,
}: {
  pathStatus: string | null | undefined;
  moduleCount: number;
  outlinePromptedAt: number | null | undefined;
  hasTeachingTurns: boolean;
}): boolean {
  return (
    pathStatus === "draft" &&
    moduleCount === 0 &&
    (outlinePromptedAt === null || outlinePromptedAt === undefined) &&
    hasTeachingTurns
  );
}

/**
 * The course whose outline prompt a path page may show: only the course
 * of the path on screen. A conversation bound elsewhere is about to move to
 * its own course's page and is prompted there.
 */
export function courseOnPath<T extends { path_id?: string | null }>(
  course: T | null | undefined,
  pathId: string,
): T | null {
  return course && pathId && course.path_id === pathId ? course : null;
}

/**
 * The course path a conversation takes once it belongs to a course (sheet
 * 4.6), or null. Learning is a mode of the one chat page, so the
 * conversation stays where it is and its next turns carry this path. Never
 * while a turn is streaming.
 */
export function courseAdoptedPath({
  status,
  course,
  sessionId,
  turnRunning,
}: {
  status: string | null | undefined;
  course: { path_id?: string | null } | null | undefined;
  sessionId: string | null | undefined;
  turnRunning: boolean;
}): string | null {
  const pathId = String(course?.path_id ?? "").trim();
  const session = String(sessionId ?? "").trim();
  if (status !== "bound" || turnRunning || !pathId || !session) return null;
  return pathId;
}

/** The binding state a picker works from: no binding reads as `none`. */
export function courseBindingState(
  binding: { state?: string } | null | undefined,
): "none" | "pending" | "declined" | "bound" {
  const state = binding?.state;
  return state === "pending" || state === "declined" || state === "bound"
    ? state
    : "none";
}

/** An open choice resolves; a bound conversation is corrected. */
export function bindingModeFor(
  state: "none" | "pending" | "declined" | "bound",
): "resolve" | "correct" {
  return state === "bound" ? "correct" : "resolve";
}
