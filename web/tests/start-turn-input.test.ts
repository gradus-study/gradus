// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import test from "node:test";

import {
  buildStartTurnInput,
  legacySendMessageInput,
} from "@/core/turn/start-turn-command";
import type { StartTurnInput } from "@/core/turn/start-turn";
import { ApiError } from "@/core/http/errors";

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
    assert.equal(wire.protocol_version, "9.0");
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

test("Mastery, references, and edit are explicit", () => {
  const wire = buildStartTurnInput({
    content: "continue",
    sessionId: "session-1",
    workspaceMode: "mastery_path",
    masteryPathId: "path-1",
    parentMessageId: 9,
    attachments: [{ type: "sent", id: "u1" }],
  });
  assert.equal(wire.parent_message_id, 9);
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

test("unknown and retired configuration fields fail without a retirement list", () => {
  for (const key of ["partner_group_references", "consult_partner_id", "future_unknown"]) {
    assert.throws(
      () => buildStartTurnInput({ content: "hi", capabilityConfig: { [key]: [] } }),
      new RegExp(`Unsupported chat configuration field: ${key}`),
    );
  }
});

test("configuration for an unknown capability requires an explicit allowed-key list", () => {
  assert.throws(
    () =>
      buildStartTurnInput({
        content: "hi",
        capability: "future_capability",
        capabilityConfig: { future_unknown: true },
      }),
    /Unsupported future_capability configuration field: future_unknown/,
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
