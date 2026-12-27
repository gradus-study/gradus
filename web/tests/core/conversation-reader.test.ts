// MIT-licensed project file (not derived from DeepTutor sources).
import assert from "node:assert/strict";
import test from "node:test";

import { createAnswerSteps } from "../../core/turn/answer-steps";
import { createConversationReader } from "../../core/turn/conversation-reader";
import { createConversationReducer, type Conversations } from "../../core/turn/conversation-reducer";
import { initialState, type ProviderState } from "../../core/turn/conversation-state";
import type { SessionDetail, SessionMessage } from "../../core/turn/session-message";
import { createStepStore } from "../../core/turn/step-store";

const saved = (
  id: number, role: "user" | "assistant", content: string, parent: number | null,
  metadata = {},
): SessionMessage => ({
  id, session_id: "s1", role, content, events: [], attachments: [], created_at: id,
  parent_message_id: parent, metadata,
});

/** A page with nothing drawn, whose server holds one conversation. */
function page(detail: Partial<SessionDetail>) {
  const reduce = createConversationReducer({ responseLanguage: () => "en" });
  const store = createStepStore<ProviderState>(initialState, () => {});
  const conversations: Conversations = {
    get: store.get,
    dispatch: (action) => store.set(reduce(store.get(), action)),
    step: store.step,
  };
  const followed: [string, string, boolean][] = [];
  const chosen: Record<string, number>[] = [];
  const at = { generation: 0 };
  const session: SessionDetail = {
    id: "s1", session_id: "s1", title: "Limits", created_at: 1, updated_at: Date.now() / 1000,
    status: "completed", messages: [], ...detail,
  };
  let reads = 0;
  const reader = createConversationReader({
    conversations,
    steps: createAnswerSteps(conversations, { getMessageTrace: () => Promise.reject(new Error()) }),
    server: {
      getSession: async () => {
        reads += 1;
        return session;
      },
      updateBranchSelection: async (_, branches) => void chosen.push(branches),
    },
    follow: (key, turnId, { parked }) => void followed.push([key, turnId, parked]),
    generation: () => at.generation,
    language: () => "en",
    answerTimeoutMs: () => 180_000,
  });
  return {
    at, chosen, conversations, followed, reader, session,
    get reads() { return reads; },
    get open() { return conversations.get().sessions.s1; },
  };
}
const active = (status: SessionDetail["status"]) => ({
  status, active_turns: [{ turn_id: "t1" }] as SessionDetail["active_turns"],
});

test("opens a conversation and follows the answer still being written", async () => {
  const { reader, followed, open: before, conversations } = page({
    ...active("running"), messages: [saved(1, "user", "Why?", null)],
  });
  assert.equal(before, undefined);
  assert.equal(reader.showCached("s1"), false);
  await reader.read("s1");

  const { messages, status, sessionTitle } = conversations.get().sessions.s1;
  assert.deepEqual(messages.map(({ role, content }) => [role, content]), [
    ["user", "Why?"], ["assistant", ""],
  ]);
  assert.deepEqual([status, sessionTitle], ["running", "Limits"]);
  assert.deepEqual(followed, [["s1", "t1", false]]);
  assert.equal(reader.showCached("s1"), true);
});

test("does not wait for a turn that went quiet long ago", async () => {
  const { reader, followed, conversations } = page({
    ...active("running"), messages: [saved(1, "user", "Why?", null)],
    updated_at: Date.now() / 1000 - 3600,
  });
  await reader.read("s1");

  const { messages, status } = conversations.get().sessions.s1;
  assert.deepEqual(followed, []);
  assert.notEqual(status, "running");
  assert.deepEqual(messages.map(({ role }) => role), ["user"]);
});

test("leaves out a saved message with nothing in it, but keeps one with only a file", async () => {
  const photo = { ...saved(1, "user", "", null), attachments: [{ type: "image", filename: "a.png" }] };
  const { reader, conversations } = page({
    messages: [photo as SessionMessage, saved(2, "assistant", "", 1), saved(3, "assistant", "So.", 1)],
  });
  await reader.read("s1");
  assert.deepEqual(conversations.get().sessions.s1.messages.map(({ id }) => id), [1, 3]);
});

test("follows a turn that waits for the student once, until the account changes", async () => {
  const { reader, followed } = page(active("waiting_input" as SessionDetail["status"]));
  await reader.read("s1");
  await reader.read("s1");
  assert.deepEqual(followed, [["s1", "t1", true]]);
  reader.reset();
  await reader.read("s1");
  assert.equal(followed.length, 2);
});

test("does not use what comes back after the account has changed", async () => {
  const { at, conversations, reader } = page({});
  const reading = reader.read("s1");
  at.generation += 1;

  assert.equal(await reading, undefined);
  assert.equal(conversations.get().sessions.s1, undefined);
});

test("reads missed turns once the conversation is quiet, and shows the student's own", async () => {
  const at = page({ messages: [saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)] });
  const { chosen, conversations, reader, session } = at;
  await reader.read("s1");
  session.messages = [
    ...session.messages, saved(3, "user", "Mine", 2), saved(5, "user", "Elsewhere", 2),
  ];
  conversations.dispatch({ type: "STREAM_START", key: "s1", startedAt: 1 });
  reader.noteMissedTurns("s1", 3);
  reader.readMissedTurns();
  assert.equal(at.reads, 1);
  conversations.dispatch({ type: "STREAM_END", key: "s1", status: "completed" });
  reader.readMissedTurns();
  assert.equal(reader.hasMissedTurns("s1"), false);
  await new Promise((resolve) => setTimeout(resolve));

  assert.equal(at.reads, 2);
  assert.deepEqual(at.open.messages.map(({ id }) => id), [1, 2, 3, 5]);
  assert.deepEqual(at.open.selectedBranches, { 2: 3 });
  assert.deepEqual(chosen, [{ 2: 3 }]);
});

test("tries again later when a turn starts before the missed ones have come", async () => {
  const { conversations, reader } = page({ messages: [saved(1, "user", "Why?", null)] });
  await reader.read("s1");
  reader.noteMissedTurns("s1", 1);
  reader.readMissedTurns();
  conversations.dispatch({ type: "STREAM_START", key: "s1", startedAt: 1 });
  await new Promise((resolve) => setTimeout(resolve));

  assert.equal(reader.hasMissedTurns("s1"), true);
});

test("asks the server only about messages whose saved ids are not known", async () => {
  const at = page({ messages: [saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)] });
  const { conversations, reader, session } = at;
  await reader.read("s1");
  const known = reader.readSeen(at.open);
  assert.ok(!(known instanceof Promise));
  assert.deepEqual([...known.seen], [1, 2]);
  assert.equal(at.reads, 1);

  conversations.dispatch({
    type: "ADD_USER_MSG", key: "s1", content: "And?", parentMessageId: 2, failedSubmissionId: "mine",
  });
  const own = at.open.messages.at(-1)!.id!;
  session.messages = [
    ...session.messages,
    saved(3, "user", "And?", 2, { client_submission_id: "other" }),
    saved(4, "user", "And?", 2, { client_submission_id: "mine" }),
    saved(5, "assistant", "Then.", 4),
  ];
  const { savedIds, seen } = await reader.readSeen(at.open);
  assert.deepEqual([...savedIds], [[own, 4]]);
  assert.deepEqual([...seen], [1, 2, 4, 5]);
});
