// MIT-licensed project file (not derived from DeepTutor sources).
import type {
  Proposal,
  ProposalKind,
} from "@/lib/course-api";

/**
 * Reading course proposals off a conversation's stream.
 *
 * The backend announces a proposal as an empty `progress` event
 * (`source: "tm_course"`, `stage: "course_binding"`) carrying
 * `metadata.tm_course_proposal`. Regenerating a turn re-issues the same
 * `proposal_id` on a newer message, and an older copy may be marked
 * `superseded`, so a proposal is read by its id and its latest copy wins.
 *
 * Kept as pure functions apart from the components, like
 * `lib/mastery-handoff.ts`, so the parsing is tested without a DOM.
 */

const PROPOSAL_KINDS: ReadonlySet<string> = new Set<ProposalKind>([
  "attach_notice",
  "candidates",
  "create",
  "shift",
  "upgrade",
]);

interface EventLike {
  type?: string;
  metadata?: Record<string, unknown> | null;
}

interface MessageLike {
  events?: ReadonlyArray<EventLike> | null;
}

function proposalOf(event: EventLike): Proposal | null {
  if (!event || event.type !== "progress") return null;
  const payload = event.metadata?.tm_course_proposal;
  if (!payload || typeof payload !== "object") return null;
  const value = payload as Partial<Proposal>;
  if (typeof value.proposal_id !== "string" || !value.proposal_id) return null;
  if (typeof value.kind !== "string" || !PROPOSAL_KINDS.has(value.kind)) return null;
  return payload as Proposal;
}

/**
 * The latest copy of each proposal, in order of first appearance. A proposal
 * whose latest copy is `superseded` is dropped.
 */
export function extractCourseProposals(
  messages: ReadonlyArray<MessageLike>,
): Proposal[] {
  return proposalsWithOwner(messages).map((entry) => entry.proposal);
}

/**
 * Like `extractCourseProposals`, with the index of the message that holds
 * each proposal's latest copy, so a list renders a card once, on that message.
 */
export function proposalsWithOwner(
  messages: ReadonlyArray<MessageLike>,
): Array<{ proposal: Proposal; messageIndex: number }> {
  const latest = new Map<string, { proposal: Proposal; messageIndex: number }>();
  messages.forEach((message, messageIndex) => {
    for (const event of message?.events ?? []) {
      const proposal = proposalOf(event);
      if (!proposal) continue;
      // Map keeps the first insertion's position: order of first appearance.
      latest.set(proposal.proposal_id, { proposal, messageIndex });
    }
  });
  return [...latest.values()].filter(
    (entry) => entry.proposal.status !== "superseded",
  );
}

/** A late name suggestion (`SESSION_META.tm_course_proposal_update`). */
export interface CourseProposalUpdate {
  proposal_id: string;
  suggested_name?: string;
  suggested_discipline?: string;
}

/** `SESSION_META.tm_course` (`deeptutor.session_course.v1`). */
export interface SessionCourseMeta {
  schema: string;
  /** `none`, `pending`, `bound` or `declined`. */
  status: string;
  course_id: string;
  canonical_name: string;
  discipline: string;
  binding_id: string;
  confirmed: boolean;
}

const text = (value: unknown) => (typeof value === "string" ? value : "");

export function sessionCourseMetaOf(value: unknown): SessionCourseMeta | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as Record<string, unknown>;
  return {
    schema: text(raw.schema),
    status: text(raw.status) || "none",
    course_id: text(raw.course_id),
    canonical_name: text(raw.canonical_name),
    discipline: text(raw.discipline),
    binding_id: text(raw.binding_id),
    confirmed: raw.confirmed === true,
  };
}

export function courseProposalUpdateOf(value: unknown): CourseProposalUpdate | null {
  if (!value || typeof value !== "object") return null;
  const raw = value as Record<string, unknown>;
  const proposalId = text(raw.proposal_id);
  if (!proposalId) return null;
  return {
    proposal_id: proposalId,
    suggested_name: text(raw.suggested_name),
    suggested_discipline: text(raw.suggested_discipline),
  };
}

/**
 * The proposal as it stands now: the stream copy, overlaid by the server's
 * current record (status after a dismiss, decline or resolve), then by a late
 * name suggestion. An empty suggestion never blanks a field.
 */
export function currentProposal(
  proposal: Proposal,
  live?: Partial<Proposal> | null,
  update?: CourseProposalUpdate | null,
): Proposal {
  const merged: Proposal = live ? { ...proposal, ...live } : proposal;
  if (!update) return merged;
  return {
    ...merged,
    suggested_name: update.suggested_name || merged.suggested_name,
    suggested_discipline:
      update.suggested_discipline || merged.suggested_discipline,
  };
}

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
