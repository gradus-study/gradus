import assert from "node:assert/strict";
import test from "node:test";
import { upgradeGradingSubmission } from "../../core/turn/upgrade-grading-submissions";
import type { FailedSubmissionRecord } from "../../core/turn/failed-submissions";

const A = "11111111-1111-4111-8111-111111111111";
const B = "22222222-2222-4222-8222-222222222222";
const file = { type: "upload", upload_id: "a".repeat(32) };
function old(edit = false): FailedSubmissionRecord {
  const command = {
    type: "start_turn", protocol_version: "8.0", content: "B wording",
    client_submission_id: edit ? B : A, attachments: [file],
    mastery_answer: null, mastery_skip: null,
  };
  return {
    submissionId: edit ? B : A, content: "B wording", savedAt: 123, capability: "chat",
    requestSnapshot: {
      content: "B wording", attachments: [{ id: file.upload_id, filename: "notes.pdf" }],
      masteryAnswer: null, masterySkip: null,
      submissionRequest: edit ? { ...command, client_submission_id: A } : command,
      ...(edit ? {
        replacementRequest: { ...command, edited_message_id: 7 },
        replacesSubmissionId: A,
      } : {}),
    },
  };
}
for (const edit of [false, true]) {
  test(`${edit ? "edited" : "ordinary"} v8 cache upgrades repeatedly to one strict v9 identity`, () => {
    const source = old(edit);
    const upgraded = upgradeGradingSubmission(source);
    assert.deepEqual(upgraded, upgradeGradingSubmission(structuredClone(source)));
    assert.deepEqual(upgraded, upgradeGradingSubmission(upgraded));
    const snapshot = upgraded.requestSnapshot as Record<string, unknown>;
    const recovery = snapshot.upgradedSubmission as {
      request: Record<string, unknown>; predecessorId?: string;
    };
    assert.equal(recovery.request.client_submission_id, `p9-${edit ? B : A}`);
    assert.equal(String(recovery.request.client_submission_id).length, 39);
    assert.equal(recovery.request.protocol_version, "9.0");
    assert.equal(recovery.request.content, "B wording");
    assert.deepEqual(recovery.request.attachments, [file]);
    assert.equal(recovery.predecessorId, edit ? A : undefined);
    assert.equal(snapshot.submissionRequest, undefined);
    assert.equal(snapshot.replacementRequest, undefined);
    assert.equal(snapshot.masteryAnswer, undefined);
    assert.equal(recovery.request.mastery_answer, undefined);
    assert.equal(recovery.request.mastery_skip, undefined);
    assert.equal(upgraded.retryRequiresReview, undefined);
    assert.equal(source.requestSnapshot && (source.requestSnapshot as Record<string, unknown>)
      .gradingRetirementMigrated, undefined);
  });
}

for (const key of ["masteryAnswer", "masterySkip"]) {
  test(`a nonempty ${key} is preserved for review but never converted into an ordinary send`, () => {
    const source = old();
    (source.requestSnapshot as Record<string, unknown>)[key] = { questionId: "q" };
    const upgraded = upgradeGradingSubmission(source);
    assert.equal(upgraded.retryRequiresReview, true);
    assert.equal((upgraded.requestSnapshot as Record<string, unknown>).upgradedSubmission, undefined);
    assert.equal((upgraded.requestSnapshot as Record<string, unknown>).submissionRequest, undefined);
    assert.equal(upgraded.content, source.content);
  });
}

for (const id of ["bad-id", "x".repeat(100), "", `p9-${A}`]) {
  test(`an anomalous old ID of length ${id.length} remains review-only`, () => {
    const source = old();
    source.submissionId = id;
    const upgraded = upgradeGradingSubmission(source);
    assert.equal(upgraded.retryRequiresReview, true);
    assert.equal((upgraded.requestSnapshot as Record<string, unknown>).upgradedSubmission, undefined);
  });
}

for (const key of ["replacesSubmissionId", "replacementRootSubmissionId"]) {
  test(`an anomalous ${key} is kept for review, never truncated or sent`, () => {
    const source = old(true);
    (source.requestSnapshot as Record<string, unknown>)[key] = "x".repeat(101);
    const upgraded = upgradeGradingSubmission(source);
    assert.equal(upgraded.retryRequiresReview, true);
    assert.equal((upgraded.requestSnapshot as Record<string, unknown>).upgradedSubmission, undefined);
    assert.equal(upgraded.content, "B wording");
  });
}
