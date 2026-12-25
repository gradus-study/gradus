// MIT-licensed project file (not derived from DeepTutor sources).
import assert from "node:assert/strict";
import test from "node:test";

import { createConversationReducer, type Action } from "../../core/turn/conversation-reducer";
import { ensureSelectedSession, initialState } from "../../core/turn/conversation-state";
import type { StreamEvent } from "../../core/turn/protocol";

function conversation() {
  const settings = { language: "zh" };
  const reduce = createConversationReducer({
    responseLanguage: () => settings.language,
    answerText: {
      extend: (shown, delta, _raw, answer) => `${shown}${delta}<${answer.language}>`,
      finish: (raw, answer) => `${raw}|${answer.capability}|${answer.language}`,
    },
  });
  let state = initialState;
  return {
    settings,
    dispatch: (action: Action) => (state = reduce(state, action)),
    get session() {
      return ensureSelectedSession(state, () => settings.language);
    },
  };
}

const content = (seq: number, text: string): StreamEvent => ({
  type: "content",
  source: "chat",
  stage: "",
  content: text,
  metadata: {},
  turn_id: "turn-1",
  seq,
  timestamp: seq,
});

test("one turn runs through the state without an interface", () => {
  const chat = conversation();
  chat.dispatch({ type: "NEW_SESSION", key: "draft", configuration: { capability: "chat" } });
  chat.dispatch({ type: "ADD_USER_MSG", key: "draft", content: "What is a pole?" });
  chat.dispatch({ type: "STREAM_START", key: "draft", startedAt: 1 });
  chat.dispatch({ type: "BIND_SERVER_SESSION", key: "draft", sessionId: "s1", turnId: "turn-1" });
  chat.dispatch({ type: "STREAM_EVENT", key: "s1", event: content(1, "A ") });
  chat.dispatch({ type: "STREAM_EVENT", key: "s1", event: content(2, "pole") });
  chat.dispatch({ type: "STREAM_EVENT", key: "s1", event: content(2, "pole") });
  assert.equal(chat.session.messages.at(-1)?.content, "A <zh>pole<zh>");
  assert.equal(chat.session.isStreaming, true);

  chat.dispatch({ type: "STREAM_END", key: "s1", status: "completed", turnId: "turn-1" });
  chat.dispatch({
    type: "RECONCILE_TURN", key: "s1", turnId: "turn-1", userMessageId: 7, assistantMessageId: 8,
  });
  const [question, answer] = chat.session.messages;
  assert.deepEqual([question.id, answer.id, answer.parentMessageId], [7, 8, 7]);
  assert.equal(answer.content, "A pole|chat|zh");
  assert.equal(chat.session.sessionId, "s1");
  assert.equal(chat.session.boundFromKey, "draft");
  assert.equal(chat.session.isStreaming, false);
});

test("a conversation takes the answer language that is set when it is opened", () => {
  const chat = conversation();
  assert.equal(chat.session.language, "zh");
  chat.settings.language = "ja";
  chat.dispatch({ type: "NEW_SESSION", key: "draft" });
  assert.equal(chat.session.language, "ja");
  chat.settings.language = "en";
  chat.dispatch({ type: "LOAD_SESSION", key: "s1", sessionId: "s1", messages: [] });
  assert.equal(chat.session.language, "en");
});
