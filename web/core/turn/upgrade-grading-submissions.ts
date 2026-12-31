// MIT-licensed project file (not derived from DeepTutor sources).
// Delete after the protocol-9 browser recovery rollout and its rollback window.
// This migrates stored records, not incoming protocol commands.
import { PROTOCOL_VERSION } from "@/contracts/parse/turn-command";
import type { FailedSubmissionRecord } from "./failed-submission-record";

const record = (value: unknown): Record<string, unknown> | undefined =>
  value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : undefined;
const retired = ["masteryAnswer", "masterySkip", "mastery_answer", "mastery_skip"];
const oldIdentity = (value: unknown): value is string => typeof value === "string" &&
  /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value);

/** One durable, repeatable migration per cache record; never replays retired actions. */
export function upgradeGradingSubmission(
  input: FailedSubmissionRecord,
): FailedSubmissionRecord {
  const snapshot = record(input.requestSnapshot);
  if (!snapshot || snapshot.gradingRetirementMigrated === true) return input;
  const original = record(snapshot.submissionRequest);
  const replacement = record(snapshot.replacementRequest);
  const containers = [snapshot, original, replacement].filter(
    (item): item is Record<string, unknown> => item !== undefined,
  );
  const old = containers.some((item) => item.protocol_version === "8.0" ||
    retired.some((key) => Object.hasOwn(item, key)));
  if (!old) return input;
  const action = containers.some((item) =>
    retired.some((key) => Object.hasOwn(item, key) && item[key] !== null),
  );
  const clean = (item: Record<string, unknown>) =>
    Object.fromEntries(Object.entries(item).filter(([key]) => !retired.includes(key)));
  const next = clean(snapshot);
  delete next.replacementRequest;
  delete next.replacesSubmissionId;
  delete next.submissionRequest;
  const wire = replacement ?? original;
  const source = replacement?.client_submission_id ?? original?.client_submission_id;
  // Old browser-generated IDs are v4 UUIDs (36 chars); the namespaced ID is
  // 39 chars, below the server's 100-char limit. Do not invent IDs for imports.
  const uncertainIdentity = !oldIdentity(input.submissionId) || source !== input.submissionId ||
    [snapshot.replacesSubmissionId, snapshot.replacementRootSubmissionId].some(
      (id) => id !== undefined && !oldIdentity(id),
    );
  if (!action && !uncertainIdentity && wire && input.submissionId) {
    next.upgradedSubmission = {
      request: {
        ...clean(wire), protocol_version: PROTOCOL_VERSION,
        client_submission_id: `p9-${input.submissionId}`,
      },
      ...(typeof snapshot.replacesSubmissionId === "string"
        ? { predecessorId: snapshot.replacesSubmissionId } : {}),
    };
    next.replacementRootSubmissionId = snapshot.replacementRootSubmissionId ??
      snapshot.replacesSubmissionId ?? input.submissionId;
  }
  next.gradingRetirementMigrated = true;
  return {
    ...input,
    requestSnapshot: next,
    ...(action || uncertainIdentity || !wire ? { retryRequiresReview: true } : {}),
  };
}
