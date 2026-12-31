// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/failed-submissions.ts.

/** Read back from the browser, where an older page may have written it, so its shape is not certain. */
export type FailedSubmissionSnapshot = unknown;

export interface FailedSubmissionRecord {
  content: string;
  capability: string;
  requestSnapshot: FailedSubmissionSnapshot;
  savedAt: number;
  /** Also sent to the server and stored on its user row. */
  submissionId?: string;
  /** Present on records written by early versions of this feature. */
  priorMatchingUserIds?: string[];
  /** The text survived, but its request context could not be restored safely. */
  retryRequiresReview?: boolean;
}
