// MIT-licensed project file (not derived from DeepTutor sources).
// Which turn, if any, a student's answer is sent to.
import assert from "node:assert/strict";
import test from "node:test";

import type { StreamEvent } from "../../core/turn/protocol";
import { replyCommand } from "../../core/turn/tutor-reply";

function question(turnId: string): StreamEvent {
  return {
    type: "tool_result", source: "chat", stage: "", content: "",
    session_id: "s1", turn_id: turnId, seq: 1, timestamp: 1,
    metadata: {
      tool_call_id: "ask-1",
      tool_metadata: { ask_user: { questions: [{ id: "topic", prompt: "Which topic?" }] } },
    },
  };
}

test("free text goes to the turn that is running", () => {
  assert.deepEqual(
    replyCommand({ messages: [], activeTurnId: "t1", isStreaming: true }, "Fourier series"),
    { type: "submit_user_reply", turn_id: "t1", text: "Fourier series" },
  );
});

test("there is nowhere to send an answer without a turn", () => {
  assert.equal(
    replyCommand({ messages: [{ events: [question("t1")] }], activeTurnId: null, isStreaming: true }, "Yes"),
    undefined,
  );
});

test("a turn shown as stopped still takes the answer to the question it has on screen", () => {
  const answers = [{ questionId: "topic", text: "Sampling" }];

  assert.deepEqual(
    replyCommand(
      { messages: [{ events: [question("t1")] }], activeTurnId: "t1", isStreaming: false },
      { answers },
    ),
    { type: "submit_user_reply", turn_id: "t1", answers },
  );
  assert.equal(
    replyCommand({ messages: [{ events: [] }], activeTurnId: "t1", isStreaming: false }, { answers }),
    undefined,
  );
});

test("an answer to another turn's question is not sent to this one", () => {
  const state = { messages: [], activeTurnId: "t2", isStreaming: true };

  assert.equal(replyCommand(state, { text: "Yes", turnId: "t1" }), undefined);
  assert.deepEqual(
    replyCommand(state, { text: "Yes", turnId: "t2" }),
    { type: "submit_user_reply", turn_id: "t2", text: "Yes" },
  );
});
