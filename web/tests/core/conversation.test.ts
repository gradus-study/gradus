// MIT-licensed project file (not derived from DeepTutor sources).
import assert from "node:assert/strict";
import test from "node:test";

import { createConversationReducer, type Action } from "../../core/turn/conversation-reducer";
import {
  ensureSelectedSession,
  initialState,
  type MessageItem,
} from "../../core/turn/conversation-state";
import type { StreamEvent } from "../../core/turn/protocol";

function conversation() {
  const settings = { language: "zh" };
  const reduce = createConversationReducer({
    responseLanguage: () => settings.language,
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
  assert.equal(chat.session.messages.at(-1)?.content, "A pole");
  assert.equal(chat.session.isStreaming, true);

  chat.dispatch({ type: "STREAM_END", key: "s1", status: "completed", turnId: "turn-1" });
  chat.dispatch({
    type: "RECONCILE_TURN", key: "s1", turnId: "turn-1", userMessageId: 7, assistantMessageId: 8,
  });
  const [question, answer] = chat.session.messages;
  assert.deepEqual([question.id, answer.id, answer.parentMessageId], [7, 8, 7]);
  assert.equal(answer.content, "A pole");
  assert.equal(chat.session.sessionId, "s1");
  assert.equal(chat.session.boundFromKey, "draft");
  assert.equal(chat.session.isStreaming, false);
});

test("a replayed event does not duplicate the words shown in the answer", () => {
  const chat = conversation();
  chat.dispatch({ type: "NEW_SESSION", key: "draft" });
  chat.dispatch({ type: "ADD_USER_MSG", key: "draft", content: "Why?" });
  chat.dispatch({ type: "STREAM_EVENT", key: "draft", event: content(1, "Because.") });
  chat.dispatch({ type: "STREAM_EVENT", key: "draft", event: content(1, "Because.") });

  assert.equal(chat.session.messages.at(-1)?.content, "Because.");
  assert.equal(chat.session.messages.at(-1)?.events?.length, 1);
});

test("an answer event after the question creates its reply under that question", () => {
  const chat = conversation();
  chat.dispatch({ type: "NEW_SESSION", key: "draft" });
  chat.dispatch({ type: "ADD_USER_MSG", key: "draft", content: "Why?" });

  chat.dispatch({ type: "STREAM_EVENT", key: "draft", event: content(1, "Because.") });

  const [question, answer] = chat.session.messages;
  assert.deepEqual(
    [question.role, answer.role, answer.content, answer.parentMessageId],
    ["user", "assistant", "Because.", question.id],
  );
});

test("a saved conversation without newer run fields opens idle with its history intact", () => {
  const chat = conversation();
  const oldAnswer = {
    id: 8,
    role: "assistant",
    content: "Saved explanation",
    parentMessageId: 7,
  } as const;

  chat.dispatch({
    type: "LOAD_SESSION",
    key: "old-session",
    sessionId: "old-session",
    messages: [oldAnswer as unknown as MessageItem],
  });

  assert.deepEqual(
    [
      chat.session.messages[0].content,
      chat.session.status,
      chat.session.activeTurnId,
      chat.session.selectedBranches,
    ],
    ["Saved explanation", "idle", null, {}],
  );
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
