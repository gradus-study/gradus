// MIT-licensed project file (not derived from DeepTutor sources).
// Which typed turn options reach the server.
import assert from "node:assert/strict";
import test from "node:test";

import { ApiError } from "../../core/http/errors";
import { buildStartTurnInput } from "../../core/turn/start-turn-command";

test("text-only whitespace is rejected with the public turn input error", () => {
  assert.throws(
    () => buildStartTurnInput({ content: " \n\t " }),
    (error) => error instanceof ApiError &&
      error.code === "invalid_turn_input" &&
      error.message === "Turn content must not be empty",
  );
});

test("a file-only question is sent with its attachment and blank text intact", () => {
  const attachments = [{ type: "upload" as const, upload_id: "upload-1" }];

  const command = buildStartTurnInput({ content: "", attachments });

  assert.equal(command.content, "");
  assert.deepEqual(command.attachments, attachments);
});

test("conversation configuration is copied into the stable server command", () => {
  const command = buildStartTurnInput({
    content: "Explain this page",
    sessionId: "session-a",
    capability: "tm_mastery",
    workspaceMode: "mastery_path",
    masteryPathId: "path-a",
    parentMessageId: 12,
    createTarget: "skill",
  });

  assert.deepEqual(
    [
      command.session_id,
      command.capability,
      command.workspace_mode,
      command.mastery_path_id,
      command.parent_message_id,
      command.create_target,
    ],
    ["session-a", "tm_mastery", "mastery_path", "path-a", 12, "skill"],
  );
});

test("the retired workspace choice never reaches the server", () => {
  assert.equal(
    Object.hasOwn(buildStartTurnInput({ content: "hello", workspaceId: "ws_a" }), "workspace_id"),
    false,
  );
  assert.equal(
    Object.hasOwn(buildStartTurnInput({ content: "hello", workspaceId: null }), "workspace_id"),
    false,
  );
  assert.equal(
    Object.hasOwn(buildStartTurnInput({ content: "continue", sessionId: "existing" }), "workspace_id"),
    false,
  );
});
