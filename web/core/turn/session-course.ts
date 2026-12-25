// MIT-licensed project file (not derived from DeepTutor sources).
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
