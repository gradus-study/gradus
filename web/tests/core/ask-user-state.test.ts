// MIT-licensed project file (not derived from DeepTutor sources).
// Whether a question card still belongs to the running turn.
import assert from "node:assert/strict";
import test from "node:test";

import {
  hasPendingAskUser,
  hasPendingUserCard,
  pendingAskUserKeyInMessages,
} from "../../core/turn/ask-user-state";
import { MASTERY_QUESTION_KIND } from "../../core/turn/mastery-question";
import type { StreamEvent } from "../../core/turn/protocol";

function ask(toolCallId: string, turnId = "turn-a"): StreamEvent {
  return {
    type: "tool_result", source: "test", stage: "", content: "",
    session_id: "session-a", turn_id: turnId, seq: 1, timestamp: 1,
    metadata: {
      tool_call_id: toolCallId,
      tool_metadata: { ask_user: { questions: [{ id: "topic", prompt: "Which topic?" }] } },
    },
  };
}

test("a resolved earlier card stays resolved when a later card is still waiting", () => {
  const events: StreamEvent[] = [
    ask("first"),
    {
      type: "progress", source: "test", stage: "", content: "",
      session_id: "session-a", turn_id: "turn-a", seq: 2, timestamp: 2,
      metadata: { ask_user_resolved: true, ask_user_tool_call_id: "first" },
    },
    ask("second"),
  ];

  assert.equal(hasPendingAskUser(events, "turn-a"), true);
  assert.equal(pendingAskUserKeyInMessages([{ events }], "turn-a"), '[["id:second"]]');
  assert.equal(hasPendingUserCard(events, "turn-a"), true);
});

test("answering one of two waiting cards leaves the other waiting", () => {
  const events: StreamEvent[] = [
    ask("first"),
    ask("second"),
    {
      type: "progress", source: "test", stage: "", content: "",
      session_id: "session-a", turn_id: "turn-a", seq: 2, timestamp: 2,
      metadata: { ask_user_resolved: true, ask_user_tool_call_id: "first" },
    },
  ];

  assert.equal(pendingAskUserKeyInMessages([{ events }], "turn-a"), '[["id:second"]]');
});

test("an old learning-mode question wants attention but does not pause its finished turn", () => {
  const card = ask("quiz");
  const payload = (card.metadata as { tool_metadata: { ask_user: Record<string, unknown> } })
    .tool_metadata.ask_user;
  payload.kind = MASTERY_QUESTION_KIND;

  assert.equal(hasPendingAskUser([card], "turn-a"), false);
  assert.equal(hasPendingUserCard([card], "turn-a"), true);
});

test("a card from another turn does not keep the current composer paused", () => {
  assert.equal(hasPendingAskUser([ask("old", "turn-old")], "turn-a"), false);
});
