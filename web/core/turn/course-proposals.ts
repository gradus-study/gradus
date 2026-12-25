// MIT-licensed project file (not derived from DeepTutor sources).
import type { CourseProposalUpdate } from "./session-course";

export interface CourseRef {
  course_id: string;
  canonical_name: string;
  discipline: string;
}

export interface ProposalCandidate extends CourseRef {
  /** Match probability; null when the matcher gave none. */
  p: number | null;
}

export type ProposalKind =
  | "attach_notice"
  | "candidates"
  | "create"
  | "shift"
  | "upgrade";

export type ProposalStatus = "open" | "accepted" | "dismissed" | "superseded";

/** The `tm_course_proposal` object, also in the REST view of a conversation. */
export interface CourseProposal {
  schema: string;
  proposal_id: string;
  session_id: string;
  turn_id: string;
  binding_id: string;
  kind: ProposalKind;
  status: ProposalStatus;
  current: CourseRef | null;
  candidates: ProposalCandidate[];
  suggested_name: string;
  suggested_discipline: string;
  legacy_path_id: string;
  fallback: boolean;
}

/**
 * Reading course proposals off a conversation's stream.
 *
 * The backend announces a proposal as an empty `progress` event
 * (`source: "tm_course"`, `stage: "course_binding"`) carrying
 * `metadata.tm_course_proposal`. Regenerating a turn re-issues the same
 * `proposal_id` on a newer message, and an older copy may be marked
 * `superseded`, so a proposal is read by its id and its latest copy wins.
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

function proposalOf(event: EventLike): CourseProposal | null {
  if (!event || event.type !== "progress") return null;
  const payload = event.metadata?.tm_course_proposal;
  if (!payload || typeof payload !== "object") return null;
  const value = payload as Partial<CourseProposal>;
  if (typeof value.proposal_id !== "string" || !value.proposal_id) return null;
  if (typeof value.kind !== "string" || !PROPOSAL_KINDS.has(value.kind)) return null;
  return payload as CourseProposal;
}

/**
 * The latest copy of each proposal, in order of first appearance. A proposal
 * whose latest copy is `superseded` is dropped.
 */
export function extractCourseProposals(
  messages: ReadonlyArray<MessageLike>,
): CourseProposal[] {
  return proposalsWithOwner(messages).map((entry) => entry.proposal);
}

/**
 * Like `extractCourseProposals`, with the index of the message that holds
 * each proposal's latest copy, so a list renders a card once, on that message.
 */
export function proposalsWithOwner(
  messages: ReadonlyArray<MessageLike>,
): Array<{ proposal: CourseProposal; messageIndex: number }> {
  const latest = new Map<string, { proposal: CourseProposal; messageIndex: number }>();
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

/**
 * The proposal as it stands now: the stream copy, overlaid by the server's
 * current record (status after a dismiss, decline or resolve), then by a late
 * name suggestion. An empty suggestion never blanks a field.
 */
export function currentProposal(
  proposal: CourseProposal,
  live?: Partial<CourseProposal> | null,
  update?: CourseProposalUpdate | null,
): CourseProposal {
  const merged: CourseProposal = live ? { ...proposal, ...live } : proposal;
  if (!update) return merged;
  return {
    ...merged,
    suggested_name: update.suggested_name || merged.suggested_name,
    suggested_discipline:
      update.suggested_discipline || merged.suggested_discipline,
  };
}

/**
 * The proposals still to be decided, each with the message its card stands under. Until the
 * server's record (`live`) is known there are none: the copy in the stream says "open" even after
 * it was settled. One the record does not have yet stands as the stream has it.
 */
export function openProposals(
  messages: ReadonlyArray<MessageLike>,
  live: Readonly<Record<string, Partial<CourseProposal>>> | null | undefined,
  updates?: Readonly<Record<string, CourseProposalUpdate>>,
): Array<{ proposal: CourseProposal; messageIndex: number }> {
  if (!live) return [];
  return proposalsWithOwner(messages).map(({ proposal, messageIndex }) => ({
    proposal: currentProposal(proposal, live[proposal.proposal_id], updates?.[proposal.proposal_id]),
    messageIndex,
  })).filter(({ proposal }) => proposal.status === "open");
}
