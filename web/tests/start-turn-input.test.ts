// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import test from "node:test";

import {
  buildStartTurnInput,
  legacySendMessageInput,
} from "../features/chat/controllers/buildStartTurnInput";
import type { StartTurnInput } from "../features/chat/model/start-turn";
import { ApiError } from "../shared/api/errors";

test("media-only turns are valid while a completely empty turn is rejected", () => {
  const attachments = [{ type: "upload" as const, upload_id: "u1" }];
  const wire = buildStartTurnInput({ content: "", attachments });
  assert.equal(wire.content, "");
  assert.equal("notebook_references" in wire, false);
  assert.deepEqual(wire.attachments, attachments);
  assert.throws(() => buildStartTurnInput({ content: "", attachments: [] }), /must not be empty/);
});

test("plain, quiz, and research turns use one typed mapper", () => {
  const matrix: StartTurnInput[] = [
    { content: "hello", capability: "chat" },
    {
      content: "quiz me",
      capability: "deep_research",
      capabilityConfig: { difficulty: "medium" },
      allowedCapabilityConfigKeys: ["difficulty"],
    },
    {
      content: "research",
      capability: "deep_research",
      capabilityConfig: { breadth: 3 },
      allowedCapabilityConfigKeys: ["breadth"],
    },
  ];
  for (const input of matrix) {
    const wire = buildStartTurnInput(input);
    assert.equal(wire.type, "start_turn");
    assert.equal(wire.protocol_version, "8.0");
    assert.equal(wire.capability, input.capability);
  }
});

test("Mastery sends tm_mastery with the mastery_path workspace mode", () => {
  const wire = buildStartTurnInput({
    content: "teach quadratic functions",
    sessionId: "session-1",
    capability: "tm_mastery",
    workspaceMode: "mastery_path",
    masteryPathId: "path-1",
    masterySessionMode: "study",
  });
  assert.equal(wire.capability, "tm_mastery");
  assert.equal(wire.workspace_mode, "mastery_path");
  assert.equal(wire.mastery_path_id, "path-1");
  assert.equal(wire.mastery_session_mode, "study");
});

test("Mastery, references, edit, and budget are explicit", () => {
  const wire = buildStartTurnInput({
    content: "continue",
    sessionId: "session-1",
    workspaceMode: "mastery_path",
    masteryPathId: "path-1",
    parentMessageId: 9,
    subagentConsultBudget: 3,
    bookReferences: [{ book_id: "book", page_ids: ["p1"] }],
    attachments: [{ type: "sent", id: "u1" }],
  });
  assert.equal(wire.parent_message_id, 9);
  assert.equal(wire.subagent_consult_budget, 3);
  assert.equal(wire.mastery_path_id, "path-1");
});

test("waiting-input replies stay commands and runtime config cannot leak into capability config", () => {
  assert.throws(
    () =>
      buildStartTurnInput({
        content: "bad",
        capabilityConfig: { _persist_user_message: false },
      }),
    (error) => error instanceof ApiError && error.code === "invalid_turn_input",
  );
  assert.throws(
    () =>
      buildStartTurnInput({
        content: "bad",
        capabilityConfig: { unexpected: true },
        allowedCapabilityConfigKeys: ["difficulty"],
      }),
    /Unsupported/,
  );

  const wire = buildStartTurnInput({ content: "ok" });
  assert.equal("subagent_consult_budget" in (wire.config ?? {}), false);
});

test("optional routing fields preserve omitted versus explicit null", () => {
  const omitted = buildStartTurnInput({ content: "append" });
  const explicit = buildStartTurnInput({
    content: "root edit",
    capability: null,
    parentMessageId: null,
  });

  assert.equal("parent_message_id" in omitted, false);
  assert.equal(explicit.parent_message_id, null);
  assert.equal(explicit.capability, null);
});

test("the positional compatibility adapter produces object-shaped input", () => {
  const input = legacySendMessageInput(
    { content: "legacy", config: { difficulty: "hard" } },
    {
      capability: "deep_research",
      allowedCapabilityConfigKeys: ["difficulty"],
      sessionId: "session-1",
    },
  );
  assert.equal(input.content, "legacy");
  assert.deepEqual(input.capabilityConfig, { difficulty: "hard" });
  assert.equal(buildStartTurnInput(input).session_id, "session-1");
});

test("retired consultation fields cannot enter capability config", () => {
  for (const key of ["consult_partner_id", "partner_discussion_group_id", "partner_group_references"]) {
    assert.throws(() => buildStartTurnInput({ content: "hi", capabilityConfig: { [key]: "id" } }), /must use its typed turn property/);
  }
});

test("a turn handed to someone names them as a typed property", () => {
  const wire = buildStartTurnInput({ content: "Why does BM25 saturate?", answerBy: "subagent:Codex" });
  assert.equal(wire.answer_by, "subagent:Codex");
  assert.deepEqual(wire.config, {});
  assert.equal(buildStartTurnInput({ content: "hi" }).answer_by, undefined);
  assert.throws(
    () => buildStartTurnInput({ content: "hi", capabilityConfig: { answer_by: "subagent:Codex" } }),
    /must use its typed turn property/,
  );
  assert.throws(
    () => buildStartTurnInput({ content: "hi", answerBy: "partner:p1" }),
    /must name a connected subagent/,
  );
});

test("chat turns have no note companion fields", () => {
  const plain = buildStartTurnInput({ content: "hello", capability: "chat" });
  assert.equal("note_document_id" in plain, false);
  assert.equal("note_generation" in plain, false);
  for (const key of ["note_document_id", "note_generation"]) {
    assert.throws(
      () => buildStartTurnInput({ content: "hello", capabilityConfig: { [key]: "old" } }),
      /Retired note field/,
    );
  }
});

test("create mode's kind is sent on every turn, string or explicitly null", () => {
  const authoring = buildStartTurnInput({ content: "call it ada-helper", createTarget: "skill" });
  assert.equal(authoring.create_target, "skill");
  const off = buildStartTurnInput({ content: "hello" });
  assert.equal(off.create_target, null);
  assert.equal("create_target" in off, true);
});
