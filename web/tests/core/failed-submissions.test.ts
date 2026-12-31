// MIT-licensed project file (not derived from DeepTutor sources).
// Recovery behavior for unsent messages in per-account browser storage.
import assert from "node:assert/strict";
import test, { beforeEach } from "node:test";

import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";
import {
  clearFailedSubmission, moveFailedSubmissions, readFailedSubmission,
  readFailedSubmissions, serverContainsFailedSubmission, storeFailedSubmission,
} from "../../core/turn/failed-submissions";

class MemoryStorage {
  values = new Map<string, string>();
  rejectWrites = false;
  maxValueLength = Number.POSITIVE_INFINITY;
  get length() { return this.values.size; }
  key(index: number) { return [...this.values.keys()][index] ?? null; }
  getItem(key: string) { return this.values.get(key) ?? null; }
  setItem(key: string, value: string) {
    if (this.rejectWrites || value.length > this.maxValueLength) {
      throw new DOMException("Storage full", "QuotaExceededError");
    }
    this.values.set(key, value);
  }
  removeItem(key: string) { this.values.delete(key); }
}

let local: MemoryStorage;
let session: MemoryStorage;
beforeEach(() => {
  local = new MemoryStorage();
  session = new MemoryStorage();
  globalThis.window = Object.assign(new EventTarget(), {
    localStorage: local, sessionStorage: session, location: new URL("https://study.invalid/"),
  }) as unknown as typeof globalThis.window;
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "synthetic-a" });
});

const save = (submissionId: string, content = "A question to recover") =>
  storeFailedSubmission("draft:algebra", {
    submissionId, content,
    requestSnapshot: { content, capability: "chat", attachments: [{ filename: "worksheet.pdf" }] },
  });

test("local/session copies and repeated stale writebacks converge on one migrated identity", () => {
  const id = "11111111-1111-4111-8111-111111111111";
  storeFailedSubmission("s1", {
    submissionId: id, content: "kept", requestSnapshot: {
      content: "kept", submissionRequest: {
        protocol_version: "8.0", client_submission_id: id, content: "kept",
        mastery_answer: null, mastery_skip: null,
      },
    },
  });
  const [key, raw] = [...local.values.entries()].find(([key]) => key.includes(".record."))!;
  session.values.set(key, raw);
  const first = readFailedSubmissions("s1");
  assert.equal((first[0].requestSnapshot as {
    upgradedSubmission: { request: { client_submission_id: string } };
  }).upgradedSubmission.request.client_submission_id, `p9-${id}`);
  local.values.set(key, raw); // Another tab writes the old copy after our upgrade.
  assert.deepEqual(readFailedSubmissions("s1"), first);
  assert.equal(local.values.get(key), session.values.get(key));
  local.values.set(key, raw);
  session.values.clear();
  local.rejectWrites = true;
  assert.equal(readFailedSubmissions("s1")[0].retryRequiresReview, true);
  assert.equal(local.values.get(key), raw);
  local.rejectWrites = false;
  assert.deepEqual(readFailedSubmissions("s1"), first);
});

test("failed messages survive reload-shaped reads and are isolated by account and session", () => {
  assert.equal(save("sub-1"), "sub-1");
  assert.equal(readFailedSubmission("draft:algebra")?.content, "A question to recover");
  assert.deepEqual(readFailedSubmissions("other-session"), []);
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "synthetic-b" });
  assert.deepEqual(readFailedSubmissions("draft:algebra"), []);
  assert.equal(save("sub-1", "A different account"), "sub-1");
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "synthetic-a" });
  assert.equal(readFailedSubmission("draft:algebra")?.content, "A question to recover");
});

test("empty submissions are skipped, malformed records are ignored, and clear is durable", () => {
  assert.equal(storeFailedSubmission("draft:algebra", {
    content: "  ", submissionId: "empty", requestSnapshot: { attachments: [] },
  }), null);
  assert.equal(save("sub-2"), "sub-2");
  local.setItem(
    "deeptutor.failedSubmissions.owner.user%3Asynthetic-a.record.draft%3Aalgebra:broken",
    "{damaged",
  );
  assert.deepEqual(readFailedSubmissions("draft:algebra").map((record) => record.submissionId), ["sub-2"]);
  assert.equal(clearFailedSubmission("draft:algebra", "sub-2"), true);
  assert.deepEqual(readFailedSubmissions("draft:algebra"), []);
  assert.equal(clearFailedSubmission("draft:algebra", "sub-2"), true);
});

test("a failed message is offered for seven days and no longer", (context) => {
  const savedAt = Date.UTC(2026, 0, 1);
  const week = 7 * 24 * 60 * 60 * 1000;
  context.mock.timers.enable({ apis: ["Date"], now: savedAt });
  assert.equal(save("sub-week"), "sub-week");
  context.mock.timers.setTime(savedAt + week);
  assert.equal(readFailedSubmission("draft:algebra")?.submissionId, "sub-week");
  context.mock.timers.setTime(savedAt + week + 1);
  assert.deepEqual(readFailedSubmissions("draft:algebra"), []);
});

test("a message containing only an attachment remains recoverable", () => {
  assert.equal(storeFailedSubmission("draft:algebra", {
    submissionId: "sub-photo",
    content: "",
    requestSnapshot: { attachments: [{ filename: "photo.png" }] },
  }), "sub-photo");
  assert.deepEqual(readFailedSubmission("draft:algebra")?.requestSnapshot, {
    attachments: [{ filename: "photo.png" }],
  });
});

test("full durable storage falls back to the same-tab copy and keeps the complete message", () => {
  local.rejectWrites = true;
  assert.equal(save("sub-3"), "sub-3");
  const restored = readFailedSubmission("draft:algebra");
  assert.equal(restored?.content, "A question to recover");
  assert.deepEqual(restored?.requestSnapshot, {
    content: "A question to recover", capability: "chat",
    attachments: [{ filename: "worksheet.pdf" }],
  });
});

test("when only the shorter text fits, recovery keeps text and asks the student to review context", () => {
  local.maxValueLength = 320;
  session.maxValueLength = 320;
  const id = storeFailedSubmission("draft:algebra", {
    submissionId: "sub-text-only",
    content: "A question to recover",
    capability: "chat",
    requestSnapshot: {
      content: "A question to recover",
      capability: "chat",
      attachments: [{ filename: "worksheet.pdf", encoded: "x".repeat(400) }],
    },
  });
  assert.equal(id, "sub-text-only");
  const restored = readFailedSubmission("draft:algebra");
  assert.equal(restored?.content, "A question to recover");
  assert.equal(restored?.submissionId, "sub-text-only");
  assert.equal(restored?.retryRequiresReview, true);
  assert.deepEqual(restored?.requestSnapshot, {
    content: "A question to recover", capability: "chat", language: "en",
    enabledTools: [], knowledgeBases: [],
  });
});

test("moving to a server session preserves the draft and clearing removes its old binding", () => {
  assert.equal(save("sub-4"), "sub-4");
  assert.deepEqual(moveFailedSubmissions("draft:algebra", "server-session", ["sub-4"]), ["sub-4"]);
  assert.deepEqual(readFailedSubmissions("draft:algebra"), []);
  assert.equal(readFailedSubmission("server-session")?.content, "A question to recover");
  assert.equal(clearFailedSubmission("server-session", "sub-4"), true);
  assert.deepEqual(readFailedSubmissions("server-session"), []);
});

test("a tab binding keeps the source draft reachable when the durable copy cannot fit", () => {
  assert.equal(save("sub-bound"), "sub-bound");
  local.rejectWrites = true;
  assert.deepEqual(moveFailedSubmissions("draft:algebra", "server-bound", ["sub-bound"]), ["sub-bound"]);
  assert.deepEqual(readFailedSubmissions("draft:algebra"), []);
  assert.equal(readFailedSubmission("server-bound")?.content, "A question to recover");
  assert.equal(clearFailedSubmission("server-bound", "sub-bound"), true);
  assert.deepEqual(readFailedSubmissions("server-bound"), []);
});

test("a replacement hides an older failed wording unless history is explicitly requested", () => {
  assert.equal(save("sub-old", "Earlier wording"), "sub-old");
  assert.equal(storeFailedSubmission("draft:algebra", {
    submissionId: "sub-new",
    content: "Reworded question",
    requestSnapshot: { content: "Reworded question", replacesSubmissionId: "sub-old" },
  }), "sub-new");
  assert.deepEqual(readFailedSubmissions("draft:algebra").map(({ submissionId }) => submissionId),
    ["sub-new"]);
  assert.deepEqual(
    readFailedSubmissions("draft:algebra", true).map(({ submissionId }) => submissionId),
    ["sub-old", "sub-new"],
  );
});

test("an unsaved clear marker leaves the only recoverable message untouched", () => {
  assert.equal(save("sub-6"), "sub-6");
  local.rejectWrites = true;
  session.rejectWrites = true;
  assert.equal(clearFailedSubmission("draft:algebra", "sub-6"), false);
  assert.equal(readFailedSubmission("draft:algebra")?.content, "A question to recover");
});

test("server acceptance matches the causal submission ID, not similar message text", () => {
  const record = { submissionId: "sub-5" };
  assert.equal(serverContainsFailedSubmission([
    { role: "user", content: "A question to recover", metadata: { client_submission_id: "another" } },
  ], record), false);
  const answer = { role: "assistant", content: "", metadata: { client_submission_id: "sub-5" } };
  assert.equal(serverContainsFailedSubmission([answer], record), false);
  assert.equal(serverContainsFailedSubmission([
    answer,
    { role: "user", content: "A question to recover", metadata: { client_submission_id: "sub-5" } },
  ], record), true);
});
