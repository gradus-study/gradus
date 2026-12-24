// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * What counts as material the draft actually uses.
 *
 * A candidate is in use when the server marks it `attached`, or when it is `checked`. The server
 * forces `checked` on for every attached candidate, so the two never disagree once the outline
 * exists; before the first outline a tick is still the learner's pending choice, which is what the
 * draft shows as selected. Counting every matched candidate instead made the card and the page
 * footer claim textbooks the course does not use.
 *
 * `overrides` carries the page's unsaved checkbox state so the footer follows a toggle immediately,
 * exactly like the knowledge-base count already did.
 */
import type { CourseDraft, CourseDraftCandidate } from "./course-api";

export function candidateSelected(
  candidate: Pick<CourseDraftCandidate, "checked" | "attached">,
): boolean {
  return Boolean(candidate.checked || candidate.attached);
}

export function selectedCandidateCount(
  candidates: readonly CourseDraftCandidate[],
  overrides?: Readonly<Record<string, boolean>>,
): number {
  return candidates.filter(
    (candidate) => overrides?.[candidate.id] ?? candidateSelected(candidate),
  ).length;
}

/**
 * Partition draft candidates into book/file materials, user uploads, and library-level knowledge bases.
 *
 * Per-document notes (`source_kind === "file"`, `document_kind === "note"`, `group === "lecture"`)
 * belong with books/materials, never in the knowledge-base list or count.
 */
export function partitionDraftCandidates(candidates: readonly CourseDraftCandidate[]) {
  const textbooks: CourseDraftCandidate[] = [];
  const uploads: CourseDraftCandidate[] = [];
  const libraries: CourseDraftCandidate[] = [];
  for (const candidate of candidates) {
    if (candidate.group === "upload") {
      uploads.push(candidate);
    } else if (
      candidate.group === "textbook" ||
      candidate.source_kind === "file" ||
      candidate.document_kind === "note"
    ) {
      textbooks.push(candidate);
    } else {
      libraries.push(candidate);
    }
  }
  return { textbooks, uploads, libraries };
}

/**
 * Attached file sources without a matching candidate (e.g. non-candidate library books added via
 * `addCourseDraftSource`) still belong with reference textbooks across reloads.
 */
export function attachedFileSources(
  attached: CourseDraft["attached"] | undefined,
  removedIds: readonly string[] = [],
) {
  return (attached ?? []).filter(
    (source) =>
      !source.candidate_id && source.kind === "file" && !removedIds.includes(source.id),
  );
}
