// MIT-licensed project file (not derived from DeepTutor sources).
// A whole turn without any interface: the real connection and conversation parts over a stand-in
// socket and server.
import assert from "node:assert/strict";
import { afterEach, beforeEach, mock, test } from "node:test";

import { createConversationReducer } from "../../core/turn/conversation-reducer";
import {
  initialState,
  type ProviderState,
  type SendMessage,
} from "../../core/turn/conversation-state";
import type { SessionDetail, SessionMessage } from "../../core/turn/session-message";
import { createStepStore } from "../../core/turn/step-store";
import { createTurnFlow, type TurnFlow } from "../../core/turn/turn-flow";
import type { TurnNotice, TurnProblem } from "../../core/turn/turn-report";
import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";

type Json = Record<string, unknown>;

class Socket extends EventTarget {
  static all: Socket[] = [];
  static reachable = true;
  readyState = 0;
  commands: Json[] = [];
  constructor() {
    super();
    Socket.all.push(this);
    queueMicrotask(() => {
      if (!Socket.reachable) return this.drop();
      this.readyState = 1;
      this.dispatchEvent(new Event("open"));
    });
  }
  send(raw: string) {
    this.commands.push(JSON.parse(raw));
  }
  close() {
    this.readyState = 3;
  }
  drop() {
    this.readyState = 3;
    this.dispatchEvent(new Event("close"));
  }
  receive(seq: number, type: string, metadata: Json = {}, content = "", over: Json = {}) {
    const data = JSON.stringify({
      protocol_version: "8.0", type, source: "chat", stage: "", content, metadata,
      session_id: "s1", turn_id: "t1", seq, timestamp: seq, ...over,
    });
    this.dispatchEvent(new MessageEvent("message", { data }));
  }
}

const saved = (
  id: number, role: "user" | "assistant", content: string, parent: number | null,
): SessionMessage => ({
  id, session_id: "s1", role, content, events: [], attachments: [], created_at: id,
  parent_message_id: parent,
});

/** A page with nothing drawn, in an open conversation whose earlier messages the server has. */
async function page(messages: SessionMessage[]) {
  const session: SessionDetail = {
    id: "s1", session_id: "s1", title: "Limits", created_at: 1, updated_at: 1,
    status: "completed", messages,
  };
  const problems: TurnProblem[] = [];
  const notices: TurnNotice[] = [];
  const sentLater: Parameters<SendMessage>[] = [];
  const reduce = createConversationReducer({ responseLanguage: () => "en" });
  const store = createStepStore<ProviderState>(initialState, () => flow.followUp());
  const conversations = {
    get: store.get,
    dispatch: (action: Parameters<typeof reduce>[1]) => store.set(reduce(store.get(), action)),
    step: store.step,
  };
  const flow: TurnFlow = createTurnFlow({
    conversations,
    server: {
      getSession: async () => session,
      updateBranchSelection: async () => {},
      getMessageTrace: () => Promise.reject(new Error()),
    },
    sendMessage: (...message) => void sentLater.push(message),
    giveBack: () => {},
    language: () => "en",
    answerTimeoutMs: () => 180_000,
    onProblem: (problem) => void problems.push(problem),
    onNotice: (notice) => void notices.push(notice),
  });
  const stop = flow.start();
  await flow.reader.read("s1");
  return {
    conversations, flow, notices, problems, sentLater, session, stop,
    get open() { return conversations.get().sessions.s1; },
    /** Ask, as the page does. */
    async ask(content: string, parentMessageId: number) {
      conversations.step(() => {
        conversations.dispatch({
          type: "ADD_USER_MSG", key: "s1", content, parentMessageId, failedSubmissionId: "mine",
        });
        flow.connections.noteTurnStart("s1");
        conversations.dispatch({ type: "STREAM_START", key: "s1", startedAt: 1 });
      });
      void flow.connections.send("s1", { type: "start_turn", content, session_id: "s1" });
      await pass(200);
    },
  };
}

/** Let time go by, and everything that was waiting for it. */
async function pass(ms: number) {
  for (let left = ms; left >= 0; left -= 100) {
    mock.timers.tick(Math.min(left, 100));
    for (let turns = 0; turns < 10; turns += 1) await Promise.resolve();
  }
}
const last = () => Socket.all.at(-1)!;

const realSocket = globalThis.WebSocket;
beforeEach(() => {
  mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now: 1_000_000 });
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  Socket.all = [];
  Socket.reachable = true;
  globalThis.WebSocket = Socket as unknown as typeof WebSocket;
});
afterEach(() => {
  mock.timers.reset();
  globalThis.WebSocket = realSocket;
});

test("runs a turn from the question to its end, through a lost connection", async () => {
  const at = await page([saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)]);
  const { conversations, flow, notices, problems, sentLater, session, stop } = at;
  await at.ask("And then?", 2);
  const first = last();
  assert.deepEqual(first.commands.map(({ type }) => type), ["start_turn"]);

  first.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  first.receive(2, "content", {}, "Then ");
  assert.equal(at.open.messages.at(-1)!.content, "Then ");
  assert.deepEqual(notices, [{ code: "filesTaken", sessionId: "s1", files: [] }]);
  conversations.dispatch({
    type: "QUEUE_MESSAGE", key: "s1",
    message: { id: "q", content: "Next", send: ["Next"], steerable: false, offeredTo: null },
  });

  first.drop();
  await pass(1_000);
  assert.notEqual(last(), first);
  assert.equal(at.open.isStreaming, true);
  const [again] = last().commands;
  assert.deepEqual([again.type, again.turn_id, again.seq], ["resume_from", "t1", 2]);

  // Another page has asked something in the meantime, and the server put this turn after it.
  session.messages = [
    ...session.messages, saved(3, "user", "Elsewhere", 2), saved(4, "assistant", "Yes.", 3),
    saved(5, "user", "And then?", 4), saved(6, "assistant", "Then this.", 5),
  ];
  last().receive(2, "content", {}, "Then ");
  last().receive(3, "content", {}, "this.");
  assert.deepEqual(sentLater, []);
  last().receive(4, "done", {
    status: "completed", user_message_id: 5, assistant_message_id: 6, parent_message_id: 4,
  });
  assert.equal(at.open.isStreaming, false);
  assert.deepEqual(sentLater, [["Next"]]);
  await pass(0);
  assert.deepEqual(at.open.messages.map(({ id, content }) => [id, content]), [
    [1, "Why?"], [2, "So."], [3, "Elsewhere"], [4, "Yes."], [5, "And then?"], [6, "Then this."],
  ]);
  assert.equal(flow.reader.hasMissedTurns("s1"), false);
  assert.deepEqual(problems, []);

  await pass(15_000);
  assert.equal(last().readyState, 3);
  assert.equal(Socket.all.length, 2);
  stop();
});

test("says so when the server cannot be reached, and leaves the words to the interface", async () => {
  const at = await page([]);
  Socket.reachable = false;
  await at.ask("Why?", 0);
  await pass(20_000);

  assert.deepEqual(at.problems, [{ code: "connectionLost" }]);
  assert.equal(at.open.isStreaming, false);
  assert.equal(at.open.messages.at(-1)!.events?.at(-1)?.metadata.problem, "connectionLost");
  at.stop();
});

test("does nothing more once it is stopped", async () => {
  const at = await page([]);
  await at.ask("Why?", 0);
  const socket = last();
  socket.receive(1, "content", {}, "So");
  at.stop();
  assert.equal(socket.readyState, 3);
  socket.receive(2, "content", {}, " what");
  await pass(400_000);

  assert.equal(at.open.messages.at(-1)!.content, "So");
  assert.equal(Socket.all.length, 1);
});

test("does not wait for the end of a turn that was refused", async () => {
  const at = await page([]);
  await at.ask("Why?", 0);
  at.conversations.dispatch({
    type: "QUEUE_MESSAGE", key: "s1",
    message: { id: "q", content: "Next", send: ["Next"], steerable: false, offeredTo: null },
  });
  last().receive(0, "protocol_error", {}, "", {
    error_code: "regenerate_busy", message: "Busy", retryable: true,
  });

  assert.deepEqual(at.problems, [{ code: "refused", message: "Busy" }]);
  assert.equal(at.flow.connections.isEnding("s1"), false);
  assert.deepEqual(at.sentLater, [["Next"]]);
  at.stop();
});

test("ignores what comes late for an account that has left", async () => {
  const at = await page([]);
  await at.ask("Why?", 0);
  const socket = last();
  socket.receive(1, "done", { status: "completed", user_message_id: 1, assistant_message_id: 2 });
  at.flow.reset();
  const before = at.conversations.get();
  // The connection of a finished turn is still open for a while.
  assert.equal(socket.readyState, 1);
  socket.receive(2, "session_meta", { title: "Theirs" });

  assert.equal(at.conversations.get(), before);
  at.stop();
});
