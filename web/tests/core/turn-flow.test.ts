// MIT-licensed project file (not derived from DeepTutor sources).
// A whole turn without any interface: the real connection and conversation parts over a stand-in
// socket and server.
import assert from "node:assert/strict";
import { mock, test } from "node:test";

import { AttachmentsRefusedError } from "../../core/turn/attachments";
import { buildVisiblePath } from "../../core/turn/message-branches";
import { createMessageList } from "../../core/turn/messages";
import { buildDeepResearchMerge, researchFollowupStatus } from "../../core/turn/research";
import { readFailedSubmissions } from "../../core/turn/failed-submissions";
import { describeOpenConversation } from "../../core/turn/open-conversation";
import {
  ConversationChangedError,
  type SessionDetail,
  type SessionMessage,
  type SubmissionReplacementReceipt,
} from "../../core/turn/session-message";
import { createTurnFlow, type TurnFlowOptions } from "../../core/turn/turn-flow";
import type { ConversationServer } from "../../core/turn/conversation-server";
import type { TurnNotice, TurnProblem } from "../../core/turn/turn-report";
import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";
import { last, pass, saved, Socket, standInBrowser, type Json } from "./stand-ins";

standInBrowser();

/** A page with nothing drawn, in an open conversation whose earlier messages the server has. */
async function page(
  messages: SessionMessage[],
  { server, ...over }: Partial<Omit<TurnFlowOptions, "server">> &
    { server?: Partial<ConversationServer> } = {},
) {
  const session: SessionDetail = {
    id: "s1", session_id: "s1", title: "Limits", created_at: 1, updated_at: 1,
    status: "completed", messages,
  };
  /** What the server says about the conversation. */
  const reads: { answer: ConversationServer["getSession"] } = { answer: async () => session };
  const problems: TurnProblem[] = [];
  const notices: TurnNotice[] = [];
  const flow = createTurnFlow({
    server: {
      getSession: (...request) => reads.answer(...request),
      updateBranchSelection: async () => {},
      getMessageTrace: () => Promise.reject(new Error()),
      replaceSubmission: () => Promise.reject(new Error()),
      supportsSubmissionReplacement: async () => false,
      uploadInlineFiles: async (files) => files,
      updateSessionTitle: async (_, title) => ({ title }),
      deleteMessage: async (_, id) => ({ detachedThreadIds: [], deletedMessageIds: [id] }),
      ...server,
    },
    language: () => "en",
    answerTimeoutMs: () => 180_000,
    onProblem: (problem) => void problems.push(problem),
    onNotice: (notice) => void notices.push(notice),
    ...over,
  });
  const stop = flow.start();
  await flow.reader.read("s1");
  return {
    flow, notices, problems, reads, session, stop,
    get open() { return flow.conversations.get().sessions.s1; },
    async ask(content: string) {
      void flow.send(content);
      await pass(200);
    },
  };
}

/** Another account takes over the page. */
function anotherAccount({ flow }: Awaited<ReturnType<typeof page>>) {
  const stopFollowing = flow.followAccount();
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "other" });
  stopFollowing();
}
/** What the turns that were started asked. */
const asked = () => Socket.all.flatMap(({ commands }) => commands)
  .flatMap(({ type, content }) => type === "start_turn" ? [content] : []);

test("shows all that a stopped turn has written, and still as stopped", async () => {
  const at = await page([saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)]);
  await at.ask("And then?");
  const socket = last();
  socket.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  socket.receive(2, "content", {}, "Then ");
  const stopped = at.flow.stop();
  await pass(0);
  const cancel = socket.commands.at(-1)!;
  assert.equal(cancel.type, "cancel_turn");
  socket.receive(0, "command_ack", {}, "", {
    command_id: cancel.command_id, command_type: "cancel_turn", accepted: true,
  });
  await stopped;
  // Asked before the server is through with the stopped turn: it waits.
  at.flow.add({ content: "Next", send: ["Next"], steerable: false });
  await pass(0);
  // On their way when the server took the stop. The second one comes twice.
  for (const [seq, words] of [[3, "th"], [4, "is"], [4, "is"]] as const) {
    socket.receive(seq, "content", {}, words);
    assert.deepEqual([at.open.isStreaming, at.open.activeTurnId, at.open.status],
      [false, null, "cancelled"]);
  }
  const answer = () => at.open.messages.find(({ content }) => content.startsWith("Then"))!;
  assert.equal(answer().content, "Then this");
  assert.equal(answer().events!.at(-1)!.metadata?.status, "cancelled");
  assert.deepEqual(asked(), ["And then?"]);
  socket.receive(5, "error", { turn_terminal: true, status: "cancelled" });
  socket.receive(6, "done", {
    status: "cancelled", user_message_id: 3, assistant_message_id: 4, parent_message_id: 2,
  });
  await pass(200);
  assert.deepEqual([answer().id, answer().content], [4, "Then this"]);
  assert.deepEqual(asked(), ["And then?", "Next"]);
  assert.deepEqual(at.problems, []);
  at.stop();
});

test("gives the rest of a stopped answer to that answer, not to the next one", async () => {
  const at = await page([saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)]);
  await at.ask("And then?");
  const socket = last();
  socket.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  socket.receive(2, "content", {}, "Then ");
  const stopped = at.flow.stop();
  await pass(0);
  socket.receive(0, "command_ack", {}, "", {
    command_id: socket.commands.at(-1)!.command_id, command_type: "cancel_turn", accepted: true,
  });
  await stopped;
  await at.ask("Next");
  socket.receive(3, "content", {}, "this");
  assert.deepEqual(at.open.messages.slice(2).map(({ content }) => content),
    ["And then?", "Then this", "Next", ""]);
  assert.equal(at.open.isStreaming, true);
  at.stop();
});

/** Asked, half answered and stopped; the server took the stop and has more on its way. */
async function stoppedHalfway() {
  const at = await page([saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)]);
  await at.ask("And then?");
  const socket = last();
  socket.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  socket.receive(2, "content", {}, "Then ");
  const stopped = at.flow.stop();
  await pass(0);
  socket.receive(0, "command_ack", {}, "", {
    command_id: socket.commands.at(-1)!.command_id, command_type: "cancel_turn", accepted: true,
  });
  await stopped;
  const [{ client_submission_id }] = socket.commands;
  const question = {
    ...saved(3, "user", "And then?", 2), metadata: { client_submission_id },
  };
  return { at, socket, question };
}

test("adds nothing to a stopped answer that was read again as saved", async () => {
  const { at, socket, question } = await stoppedHalfway();
  Object.assign(at.session, { status: "cancelled", messages: [
    ...at.session.messages, question,
    { ...saved(4, "assistant", "Then this", 3), events: [{
      type: "done", source: "", stage: "", content: "", turn_id: "t1", seq: 6, timestamp: 1,
      metadata: { turn_terminal: true, status: "cancelled" },
    }] },
  ] });
  await at.flow.reader.read("s1");
  assert.equal(at.open.messages.at(-1)!.content, "Then this");
  socket.receive(3, "content", {}, "this");
  assert.equal(at.open.messages.at(-1)!.content, "Then this");
  at.stop();
});

test("adds nothing to a stopped answer that another connection brings again", async () => {
  const { at, socket, question } = await stoppedHalfway();
  socket.receive(3, "content", {}, "th");
  Object.assign(at.session, {
    status: "running", updated_at: Date.now() / 1_000,
    active_turns: [{ id: "t1", turn_id: "t1" }], messages: [...at.session.messages, question],
  });
  await at.flow.reader.read("s1");
  await pass(1_000);
  const again = last();
  assert.notEqual(again, socket);
  again.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  again.receive(2, "content", {}, "Then ");
  socket.receive(4, "content", {}, "is");
  again.receive(3, "content", {}, "th");
  again.receive(4, "content", {}, "is");
  assert.equal(at.open.messages.at(-1)!.content, "Then this");
  at.stop();
});

test("runs a turn from the question to its end, through a lost connection", async () => {
  const at = await page([saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)]);
  const { flow, notices, problems, session, stop } = at;
  await at.ask("And then?");
  const first = last();
  assert.deepEqual(first.commands.map(({ type }) => type), ["start_turn"]);

  first.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  first.receive(2, "content", {}, "Then ");
  assert.equal(at.open.messages.at(-1)!.content, "Then ");
  assert.deepEqual(notices, [{ code: "filesTaken", sessionId: "s1", files: [] }]);
  flow.add({ content: "Next", send: ["Next"], steerable: false });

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
  assert.deepEqual(asked(), ["And then?"]);
  last().receive(4, "done", {
    status: "completed", user_message_id: 5, assistant_message_id: 6, parent_message_id: 4,
  });
  await pass(200);
  assert.deepEqual(asked(), ["And then?", "Next"]);
  const [, finished] = Socket.all;
  assert.equal(finished.readyState, 1);
  session.messages = [
    ...session.messages, saved(7, "user", "Next", 6), saved(8, "assistant", "Yes.", 7),
  ];
  last().receive(1, "done", {
    status: "completed", user_message_id: 7, assistant_message_id: 8, parent_message_id: 6,
  }, "", { turn_id: "t2" });
  await pass(0);
  assert.deepEqual(at.open.messages.map(({ id, content }) => [id, content]), [
    [1, "Why?"], [2, "So."], [3, "Elsewhere"], [4, "Yes."], [5, "And then?"], [6, "Then this."],
    [7, "Next"], [8, "Yes."],
  ]);
  assert.equal(flow.reader.hasMissedTurns("s1"), false);
  assert.deepEqual(problems, []);

  await pass(25_000);
  assert.deepEqual(Socket.all.map(({ readyState }) => readyState), [3, 3, 3]);
  assert.equal(Socket.all.length, 3);
  stop();
});

test("says so when the server cannot be reached, and leaves the words to the interface", async () => {
  const at = await page([]);
  await at.ask("Why?");
  Socket.reachable = false;
  last().drop();
  await pass(20_000);

  assert.deepEqual(at.problems, [{ code: "connectionLost" }]);
  assert.equal(at.open.isStreaming, false);
  assert.equal(at.open.messages.at(-1)!.events?.at(-1)?.metadata.problem, "connectionLost");

  // Whether the lost one has arrived is not known, so it does not go again by itself.
  Socket.reachable = true;
  await at.ask("Something else");
  assert.deepEqual(last().commands.map(({ content }) => content), ["Something else"]);
  at.stop();
});

test("does nothing more once it is stopped", async () => {
  const at = await page([]);
  await at.ask("Why?");
  const socket = last();
  socket.receive(1, "content", {}, "So");
  at.stop();
  assert.equal(socket.readyState, 3);
  socket.receive(2, "content", {}, " what");
  await pass(400_000);

  assert.equal(at.open.messages.at(-1)!.content, "So");
  assert.equal(Socket.all.length, 1);
});

test("offers a first question that fails later in the new conversation that is open by then", async () => {
  for (const fail of [
    () => refuse("start_turn_rejected"), () => refuse("attachment_unavailable"),
    async () => { Socket.reachable = false; last().drop(); await pass(200_000); },
  ]) {
    const { ask, flow, stop } = await page([]);
    flow.startConversation();
    await ask("Why?");
    const second = flow.startConversation();
    const shown = () => flow.conversations.get().sessions[second].messages
      .map(({ content, failedSubmission }) => [content, failedSubmission]);
    assert.deepEqual(shown(), []);
    await fail();
    await pass(200);
    assert.deepEqual(shown(), [["Why?", true]]);
    assert.equal(flow.conversations.get().selectedKey, second);
    assert.equal(flow.discardUnsent(flow.conversations.get().sessions[second].messages[0].id!), true);
    Socket.reachable = true;
    stop();
  }
});

test("does not wait for the end of a turn that was refused", async () => {
  const at = await page([]);
  await at.ask("Why?");
  at.flow.add({ content: "Next", send: ["Next"], steerable: false });
  last().receive(0, "protocol_error", {}, "", {
    error_code: "regenerate_busy", message: "Busy", retryable: true,
  });

  assert.deepEqual(at.problems, [{ code: "refused", message: "Busy" }]);
  await pass(200);
  assert.deepEqual(asked(), ["Why?", "Next"]);
  at.stop();
});

test("does not end the next turn when the connection of the last one comes back", async () => {
  const at = await page([]);
  await at.ask("Why?");
  const first = last();
  first.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  first.receive(2, "done", { status: "failed", user_message_id: 1, assistant_message_id: 2 });
  await at.ask("Next");
  const next = last();
  assert.notEqual(next, first);
  next.receive(1, "session", { session_id: "s1", turn_id: "t2" }, "", { turn_id: "t2" });
  first.drop();
  await pass(1_000);
  const back = last();
  assert.equal(back.commands[0].turn_id, "t1");
  // What the server answers to one that asks for the rest of a turn that is over.
  back.receive(3, "error", { turn_terminal: true, status: "failed", synthesized: true }, "Failed");
  back.receive(4, "done", { status: "failed", synthesized: true });
  assert.deepEqual([at.open.isStreaming, at.open.activeTurnId], [true, "t2"]);

  back.receive(5, "session_meta", { title: "Causes" });
  assert.equal(at.open.sessionTitle, "Causes");
  await pass(30_000);
  assert.deepEqual([first.readyState, back.readyState, next.readyState], [3, 3, 1]);
  next.receive(2, "content", {}, "So.", { turn_id: "t2" });
  assert.equal(at.open.messages.at(-1)!.content, "So.");
  at.stop();
});

test("ignores what comes late for an account that has left", async () => {
  const at = await page([]);
  await at.ask("Why?");
  const socket = last();
  socket.receive(1, "done", { status: "completed", user_message_id: 1, assistant_message_id: 2 });
  // The connection of a finished turn is still open for a while.
  assert.equal(socket.readyState, 1);
  anotherAccount(at);
  const before = at.flow.state.get();
  const { selectedKey, sessions } = before.conversations;
  assert.deepEqual(Object.keys(sessions), [selectedKey]);
  assert.deepEqual([sessions[selectedKey!].messages, before.returned], [[], {}]);
  assert.equal(socket.readyState, 3);
  socket.receive(2, "session_meta", { title: "Theirs" });
  assert.equal(at.flow.state.get(), before);
  await pass(60_000);

  assert.equal(at.flow.conversations.get().sessions, sessions);
  assert.equal(Socket.all.length, 1);
  at.stop();
});

const inline = [{ type: "image", filename: "a.png", base64: "QQ==" }];

test("is busy from the moment a message is sent", async () => {
  let arrive = () => {};
  const upload = new Promise<void>((resolve) => void (arrive = resolve));
  const at = await page([], {
    server: { uploadInlineFiles: async () => (await upload, [{ type: "image", id: "u" }]) },
  });
  void at.flow.send("First", inline);
  at.flow.add({ content: "Second", send: ["Second"], steerable: false });
  await pass(200);
  assert.deepEqual(asked(), []);
  arrive();
  await pass(1_000);

  assert.deepEqual(asked(), ["First"]);
  at.stop();
});

test("goes on with the next message when the one before is not sent", async () => {
  let fail = () => {};
  const upload = new Promise<never>((_, reject) => void (fail = () => reject(new Error())));
  const at = await page([], { server: { uploadInlineFiles: () => upload } });
  void at.flow.send("First", inline);
  at.flow.add({ content: "Second", send: ["Second"], steerable: false });
  await pass(200);
  fail();
  await pass(1_000);

  assert.deepEqual(at.problems, [{ code: "filesNotUploaded" }]);
  assert.deepEqual(asked(), ["Second"]);
  at.stop();
});

test("reports once the state is right, and lives with an interface that fails", async (t) => {
  const failed = t.mock.method(console, "error", () => {});
  const states: boolean[] = [];
  const at = await page([], {
    onProblem: () => {
      states.push(at.open.isStreaming);
      throw new Error("broken interface");
    },
  });
  await at.ask("Why?");
  last().receive(0, "protocol_error", {}, "", {
    error_code: "regenerate_busy", message: "Busy", retryable: true,
  });

  assert.deepEqual(states, [false]);
  assert.equal(failed.mock.callCount(), 1);
  await at.ask("Again?");
  assert.deepEqual(asked(), ["Why?", "Again?"]);
  at.stop();
});

test("works until the last one who started it has left", async () => {
  const at = await page([]);
  const stop = at.flow.start();
  at.stop();
  at.stop();
  await at.ask("Why?");
  const socket = last();
  assert.equal(socket.readyState, 1);
  stop();
  assert.equal(socket.readyState, 3);

  assert.equal(await at.flow.send("Too late"), false);
  await at.flow.regenerate();
  await at.flow.retryFailed();
  await pass(1_000);
  assert.deepEqual(asked(), ["Why?"]);
  assert.equal(Socket.all.length, 1);
  assert.equal(at.open.messages.some(({ content }) => content === "Too late"), false);
});

test("does not take a message before it is started", () => {
  const flow = createTurnFlow({
    server: {} as ConversationServer,
    language: () => "en", answerTimeoutMs: () => 1, onProblem: () => {}, onNotice: () => {},
  });
  assert.throws(() => void flow.send("Why?"), /start\(\)/);
  assert.deepEqual(flow.conversations.get().sessions, {});
});

/** Something the server has not answered yet. */
function pending<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const refuse = (error_code: string) => last().receive(
  0, "protocol_error", {}, "", { error_code, message: "Refused", retryable: true },
);

for (const arrives of [true, false]) {
  test(`drops a message whose file ${arrives ? "arrives" : "fails"} for another account`, async () => {
    const upload = pending<never[]>();
    const at = await page([], { server: { uploadInlineFiles: () => upload.promise } });
    const sent = at.flow.send("First", inline);
    anotherAccount(at);
    await at.flow.reader.read("s1");
    if (arrives) upload.resolve([]);
    else upload.reject(new Error());
    await pass(1_000);

    assert.equal(await sent, false);
    assert.deepEqual([asked(), at.problems, at.open.messages], [[], [], []]);
    at.stop();
  });
}

test("asks the server once about a failed question, and says nothing to another account", async () => {
  const slow = pending<SessionDetail>();
  let asks = 0;
  const at = await page([]);
  await at.ask("Why?");
  last().receive(1, "done", { status: "failed", user_message_id: 1, assistant_message_id: 2 });
  at.reads.answer = () => (asks += 1, slow.promise);
  void at.flow.retryFailed();
  void at.flow.retryFailed();
  assert.equal(asks, 1);
  anotherAccount(at);
  slow.reject(new Error("offline"));
  await pass(200);

  assert.deepEqual(at.problems, []);
  at.stop();
});

test("does not write an answer again for another account", async () => {
  const messages = [saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)];
  const slow = pending<SessionDetail>();
  const at = await page([]);
  await at.ask("Why?");
  // The turn does not say what it saved, so the rows have to be looked up.
  last().receive(1, "done", { status: "failed" });
  at.reads.answer = () => slow.promise;
  void at.flow.regenerate();
  anotherAccount(at);
  at.reads.answer = async () => at.session;
  at.session.messages = messages;
  await at.flow.reader.read("s1");
  slow.resolve(at.session);
  await pass(1_000);

  assert.equal(at.open.messages[1].content, "So.");
  assert.equal(Socket.all.flatMap(({ commands }) => commands)
    .some(({ type }) => type === "regenerate"), false);
  at.stop();
});

test("forgets a returned message and what was still to be said with the account", async () => {
  const at = await page([]);
  await at.ask("Why?");
  refuse("attachment_unavailable");
  assert.equal(at.flow.state.get().returned.s1?.content, "Why?");
  await at.ask("Why not?");
  const before = at.problems.length;
  at.flow.conversations.step(() => {
    refuse("regenerate_busy");
    anotherAccount(at);
  });

  assert.deepEqual(at.flow.state.get().returned, {});
  assert.equal(at.problems.length, before);
  at.stop();
});

test("does not put the answer of a stopped retry in the place of a later message", async () => {
  const at = await page([saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)]);
  await at.flow.regenerate();
  await at.flow.stop();
  await at.ask("Next");
  refuse("start_turn_rejected");

  assert.equal(at.open.messages.at(-1)!.content, "Next");
  assert.equal(at.open.messages.at(-1)!.failedSubmission, true);
  at.stop();
});

test("does not give the turn that waits a reply to a question of another turn", async () => {
  const at = await page([]);
  await at.ask("Why?");
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "tool_result", {
    tool_call_id: "c",
    tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } },
  });
  const replies = () => Socket.all.flatMap(({ commands }) => commands)
    .filter(({ type }) => type === "submit_user_reply").map(({ turn_id, text }) => [turn_id, text]);

  const old = at.flow.reply({ text: "Old", turnId: "t0" });
  await pass(0);
  assert.deepEqual(replies(), []);
  assert.equal(await old, false);
  // Nothing confirms this one before the page is gone.
  const lost = assert.rejects(at.flow.reply({ text: "New", turnId: "t1" }));
  await pass(0);
  assert.deepEqual(replies(), [["t1", "New"]]);
  at.stop();
  await lost;
});

test("opens no connection for a reply after the end", async () => {
  const at = await page([]);
  await at.ask("Why?");
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "tool_result", {
    tool_call_id: "c",
    tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } },
  });
  at.stop();

  assert.equal(await at.flow.reply("A"), false);
  assert.equal(Socket.all.length, 1);
});

test("puts a failed answer back when the question cannot be sent again", async () => {
  let isDown = false;
  const at = await page([], {
    server: {
      uploadInlineFiles: async (files) => isDown ? Promise.reject(new Error()) : files,
    },
  });
  void at.flow.send("Why?", inline);
  await pass(1_000);
  last().receive(1, "content", {}, "Half an ans");
  last().receive(2, "done", { status: "failed" });
  isDown = true;
  await at.flow.retryFailed();
  await pass(0);

  assert.deepEqual(at.problems, [{ code: "filesNotUploaded" }]);
  assert.deepEqual(at.open.messages.map(({ content }) => content), ["Why?", "Half an ans"]);
  assert.deepEqual(asked(), ["Why?"]);
  at.stop();
});

/** Start a conversation that the server does not have yet. */
function newConversation({ flow }: Awaited<ReturnType<typeof page>>) {
  const key = flow.startConversation();
  return () => flow.conversations.get().sessions[key];
}

test("does not send a reworded unsent message in a conversation opened meanwhile", async () => {
  const supported = pending<boolean>();
  const replaced: string[] = [];
  const at = await page([], {
    server: {
      supportsSubmissionReplacement: () => supported.promise,
      replaceSubmission: async (id) => (replaced.push(id), Promise.reject(new Error())),
    },
  });
  const draft = newConversation(at);
  await at.ask("Old words");
  await at.flow.stop();
  const edited = at.flow.edit(draft().messages[0].id!, "New words");
  await at.flow.reader.read("s1");
  supported.resolve(true);
  await pass(1_000);

  assert.equal(await edited, false);
  assert.deepEqual([replaced, at.open.messages], [[], []]);
  const [message] = draft().messages;
  assert.deepEqual([message.content, message.failedSubmission], ["Old words", true]);
  at.stop();
});

for (const does of ["starts a conversation", "asks something else"]) {
  test(`does not send a reworded question when the student ${does} meanwhile`, async () => {
    const at = await page([]);
    await at.ask("Why?");
    // The turn does not say what it saved, so the question has to be looked up.
    last().receive(1, "done", { status: "failed" });
    const slow = pending<SessionDetail>();
    at.reads.answer = () => slow.promise;
    const [question] = at.open.messages;
    const edited = at.flow.edit(question.id!, "Why not?");
    const draft = does === "starts a conversation" ? newConversation(at) : undefined;
    if (!draft) await at.ask("And then?");
    slow.resolve({
      ...at.session,
      messages: [
        {
          ...saved(1, "user", "Why?", null),
          metadata: { client_submission_id: question.failedSubmissionId },
        },
        saved(2, "assistant", "So.", 1),
      ],
    });
    await pass(1_000);

    assert.equal(await edited, false);
    assert.deepEqual(asked(), draft ? ["Why?"] : ["Why?", "And then?"]);
    if (draft) assert.deepEqual(draft().messages, []);
    assert.equal(at.open.messages[0].content, "Why?");
    at.stop();
  });
}

for (const leaves of ["conversation", "account"]) {
  test(`does not take a reworded message along to another ${leaves}`, async () => {
    // The answer to the first try is lost, so the browser keeps the new wording to repeat it.
    const first = await page([], {
      server: {
        supportsSubmissionReplacement: async () => true,
        replaceSubmission: () => Promise.reject(new Error()),
      },
    });
    await first.ask("Old words");
    await first.flow.stop();
    assert.equal(await first.flow.edit(first.open.messages[0].id!, "New words"), false);
    first.stop();

    const supported = pending<boolean>();
    const at = await page([], {
      server: {
        supportsSubmissionReplacement: () => supported.promise,
        replaceSubmission: () => Promise.reject(new AttachmentsRefusedError([])),
      },
    });
    const message = at.open.messages.find(
      ({ requestSnapshot }) => requestSnapshot?.replacesSubmissionId,
    )!;
    const retried = at.flow.retryUnsent(message.id!);
    if (leaves === "account") {
      anotherAccount(at);
      await at.flow.reader.read("s1");
    } else {
      newConversation(at);
    }
    supported.resolve(true);
    await pass(1_000);

    assert.equal(await retried, false);
    assert.deepEqual(at.flow.state.get().returned, {});
    if (leaves === "account") {
      assert.deepEqual(at.open.messages, []);
      // The browser still has it for the account that wrote it.
      updateRecoveryPrincipal({ enabled: false, authenticated: true });
      await at.flow.reader.read("s1");
    }
    assert.equal(at.open.messages.some(({ content }) => content === "New words"), true);
    at.stop();
  });
}

for (const does of ["retries it again", "had reworded it"]) {
  test(`sends an unsent message once when the student comes back and ${does}`, async () => {
    // The browser keeps the new wording, because the answer to the first try is lost.
    const first = await page([], {
      server: {
        supportsSubmissionReplacement: async () => true,
        replaceSubmission: () => Promise.reject(new Error()),
      },
    });
    await first.ask("Old words");
    await first.flow.stop();
    assert.equal(await first.flow.edit(first.open.messages[0].id!, "New words"), false);
    first.stop();

    const supported = pending<boolean>();
    let requests = 0;
    const at = await page([], {
      server: {
        supportsSubmissionReplacement: () => supported.promise,
        replaceSubmission: async (_, request) => {
          requests += 1;
          return {
            status: "started", session_id: "s1",
            submission_id: String(request.client_submission_id),
            turn: { id: "t2", status: "running" },
          };
        },
      },
    });
    const again = does === "had reworded it" ? "Newer words" : "New words";
    const retry = () => {
      const { id } = at.open.messages.find(
        ({ requestSnapshot }) => requestSnapshot?.replacesSubmissionId,
      )!;
      return again === "New words" ? at.flow.retryUnsent(id!) : at.flow.edit(id!, again);
    };
    const sent = [retry()];
    newConversation(at);
    await at.flow.reader.read("s1");
    if (again === "New words") sent.push(retry());
    supported.resolve(true);
    await pass(1_000);

    assert.equal((await Promise.all(sent)).every(Boolean), true);
    // Before a new wording, the one before is settled.
    assert.equal(requests, again === "New words" ? 1 : 2);
    assert.deepEqual(at.open.messages.map(({ content }) => content), [again, ""]);
    at.stop();
  });
}

test("does not miss the message that a reworded one has replaced", async () => {
  const at = await page([], {
    server: {
      supportsSubmissionReplacement: async () => true,
      replaceSubmission: async () => ({
        status: "started", session_id: "s2", submission_id: "new",
        turn: { id: "t2", status: "running" },
      }),
    },
  });
  const draft = newConversation(at);
  await at.ask("Old words");
  await at.flow.stop();
  assert.equal(await at.flow.edit(draft().messages[0].id!, "New words"), true);
  await pass(200);
  last().receive(1, "session", { session_id: "s2", turn_id: "t2" }, "", {
    session_id: "s2", turn_id: "t2",
  });

  assert.deepEqual(at.problems, []);
  assert.deepEqual(
    at.flow.conversations.get().sessions.s2.messages.map(({ content }) => content),
    ["New words", ""],
  );
  at.stop();
});

for (const taken of [true, false]) {
  test(`stays with the unsent message when its last wording ${taken ? "arrived" : "was refused"} late`,
    async () => {
      const settled = pending<SubmissionReplacementReceipt>();
      let tries = 0;
      const at = await page([], {
        server: {
          supportsSubmissionReplacement: async () => true,
          replaceSubmission: () =>
            (tries += 1) === 1 ? Promise.reject(new Error()) : settled.promise,
        },
      });
      const draft = newConversation(at);
      await at.ask("Old words");
      await at.flow.stop();
      const { id } = draft().messages[0];
      // Whether this one has arrived is not known, so it is asked for again before the next.
      assert.equal(await at.flow.edit(id!, "New words"), false);
      const edited = at.flow.edit(id!, "Newer words");
      await pass(0);
      await at.flow.reader.read("s1");
      if (taken) {
        settled.resolve({
          status: "started", session_id: "s2", submission_id: "new",
          turn: { id: "t2", status: "running" },
        });
      } else {
        settled.reject(new ConversationChangedError());
      }
      await pass(1_000);

      assert.equal(await edited, false);
      assert.equal(tries, 2);
      assert.deepEqual(at.open.messages, []);
      assert.equal(draft().messages[0].content, "Old words");
      at.stop();
    });
}

for (const outcome of ["is taken", "is held back", "needs another file"]) {
  test(`forgets the earlier wordings once a later one ${outcome}`, async () => {
    let isDown = true;
    let isLast = false;
    const requests: unknown[] = [];
    const at = await page([], {
      server: {
        supportsSubmissionReplacement: async () => true,
        // The first answer to each wording is lost, except for the last one. The one before is
        // asked for again before the next.
        replaceSubmission: async (_, request) => {
          const isRepeated = requests.includes(request.client_submission_id);
          requests.push(request.client_submission_id);
          if (!isRepeated && isDown) throw new Error("offline");
          if (isLast && !isRepeated && outcome === "is held back") {
            throw new ConversationChangedError();
          }
          if (isLast && !isRepeated && outcome === "needs another file") {
            throw new AttachmentsRefusedError([]);
          }
          return {
            status: "started", session_id: "s1",
            submission_id: String(request.client_submission_id),
            turn: { id: "t2", status: "running" },
          };
        },
      },
    });
    await at.ask("Wording 1");
    await at.flow.stop();
    const { id } = at.open.messages[0];
    for (const text of ["Wording 2", "Wording 3"]) {
      assert.equal(await at.flow.edit(id!, text), false);
      await pass(100);
    }
    isDown = false;
    isLast = true;
    assert.equal(await at.flow.edit(id!, "Wording 4"), true);
    assert.equal(requests.length, 5);
    const returned = at.flow.state.get().returned.s1?.content;
    await at.flow.reader.read("s1");

    // The browser's copy of the last one stays until the server is seen to have it.
    assert.deepEqual(
      at.open.messages.filter(({ role }) => role === "user").map(({ content }) => content),
      outcome === "needs another file" ? [] : ["Wording 4"],
    );
    assert.equal(returned, outcome === "needs another file" ? "Wording 4" : undefined);
    at.stop();
  });
}

test("a new conversation can be told apart by one key from its start on", async () => {
  const at = await page([]);
  const draft = newConversation(at);
  const { key } = draft();
  await at.ask("Why?");
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "done", {
    status: "completed", user_message_id: 1, assistant_message_id: 2,
  });
  assert.equal(at.open.boundFromKey, key);
  await at.flow.reader.read("s1");
  await at.flow.reader.read("s1", { revalidate: true });

  assert.equal(at.open.boundFromKey, key);
  at.stop();
});

const whyAndSo = () => [saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)];

test("deletes a question in its own conversation when the student has gone to another", async () => {
  const deleted = pending<{ detachedThreadIds: string[]; deletedMessageIds: number[] }>();
  const at = await page(whyAndSo(), { server: { deleteMessage: () => deleted.promise } });
  const result = at.flow.deleteQuestion(1);
  const draft = newConversation(at);
  at.flow.change({ activeCapability: "chat" });
  deleted.resolve({ detachedThreadIds: ["side"], deletedMessageIds: [1, 2] });

  assert.deepEqual(await result, { detachedThreadIds: ["side"], deletedMessageIds: [1, 2] });
  assert.deepEqual(at.open.messages, []);
  assert.equal(at.flow.conversations.get().sessions[draft().key], draft());
  assert.equal(at.flow.conversations.get().selectedKey, draft().key);
  assert.deepEqual([at.notices, at.problems], [[{ code: "conversationsChanged" }], []]);
  at.stop();
});

for (const leaves of [false, true]) {
  test(`${leaves ? "says nothing to another account" : "says so"} when a question is not deleted`,
    async (t) => {
      t.mock.method(console, "error", () => {});
      const refused = pending<never>();
      const at = await page(whyAndSo(), { server: { deleteMessage: () => refused.promise } });
      const result = at.flow.deleteQuestion(1);
      await pass(0);
      if (leaves) anotherAccount(at);
      refused.reject(new Error("offline"));

      assert.deepEqual(await result, { detachedThreadIds: [], deletedMessageIds: [] });
      assert.deepEqual(at.problems, leaves ? [] : [{ code: "deleteFailed" }]);
      if (!leaves) assert.equal(at.open.messages.length, 2);
      at.stop();
    });
}

test("deletes nothing while an answer is running, or when its saved id comes for another account", async () => {
  const deleted: number[] = [];
  const at = await page(whyAndSo(), {
    server: { deleteMessage: async (_, id) => (deleted.push(id), Promise.reject(new Error())) },
  });
  await at.ask("And then?");
  await at.flow.deleteQuestion(1);
  assert.deepEqual(deleted, []);
  at.flow.conversations.dispatch({ type: "STREAM_END", key: "s1", status: "cancelled" });

  // The question still has its temporary id, so the conversation is read for the saved one. The
  // reader gives nothing to another account.
  const found = pending<SessionDetail>();
  at.reads.answer = () => found.promise;
  const result = at.flow.deleteQuestion(at.open.messages.at(-2)!.id!);
  await pass(0);
  anotherAccount(at);
  found.resolve({ ...at.session, messages: [...at.session.messages, {
    ...saved(3, "user", "And then?", 2),
    metadata: { client_submission_id: last().commands[0].client_submission_id },
  }] });
  await result;
  assert.deepEqual(deleted, []);
  at.stop();
});

test("gives a new title to the conversation it was meant for", async () => {
  const renamed = pending<{ title: string }>();
  const asked: string[][] = [];
  const at = await page(whyAndSo(), {
    server: { updateSessionTitle: (...request) => (asked.push(request), renamed.promise) },
  });
  const result = at.flow.rename("  Limits, again ");
  const draft = newConversation(at);
  renamed.resolve({ title: "Limits again" });
  await result;

  assert.deepEqual(asked, [["s1", "Limits, again"]]);
  assert.deepEqual([at.open.sessionTitle, draft().sessionTitle], ["Limits again", ""]);
  at.stop();
});

test("keeps the version the student chose, here and on the server", async () => {
  const chosen: unknown[] = [];
  const at = await page([
    ...whyAndSo(), saved(3, "user", "Why not?", null), saved(4, "assistant", "No.", 3),
  ], { server: { updateBranchSelection: async (...request) => void chosen.push(request) } });
  at.flow.showVersion(null, 1);
  // One that is not saved yet stays with this page.
  at.flow.showVersion(1, -5);

  assert.deepEqual(at.open.selectedBranches, { null: 1, 1: -5 });
  assert.deepEqual(chosen, [["s1", { null: 1 }]]);
  at.stop();
});

test("clears the page only when a known account is followed by another one", async () => {
  updateRecoveryPrincipal(null);
  const at = await page(whyAndSo());
  const stopFollowing = at.flow.followAccount();
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "a" });
  assert.equal(at.open.messages.length, 2);
  assert.deepEqual(at.notices, []);

  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "b" });
  const { selectedKey, sessions } = at.flow.conversations.get();
  assert.deepEqual(Object.keys(sessions), [selectedKey]);
  assert.deepEqual(at.notices, [{ code: "accountChanged" }]);

  stopFollowing();
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "c" });
  assert.equal(at.flow.conversations.get().selectedKey, selectedKey);
  at.stop();
});

test("clears the page when another account came before it was followed", async () => {
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "a" });
  const at = await page(whyAndSo());
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "b" });
  assert.equal(at.open.messages.length, 2);
  const seen: (string | null)[] = [];
  const stopListening = at.flow.state.subscribe(
    () => void seen.push(at.flow.conversations.get().selectedKey),
  );
  const stopFollowing = at.flow.followAccount();

  const { selectedKey, sessions } = at.flow.conversations.get();
  assert.deepEqual(Object.keys(sessions), [selectedKey]);
  assert.deepEqual(sessions[selectedKey!].messages, []);
  assert.deepEqual(at.notices, [{ code: "accountChanged" }]);
  // Nothing is ever drawn without an open conversation.
  assert.deepEqual(seen, [selectedKey]);
  stopListening();
  stopFollowing();
  at.stop();
});

test("sets up the conversation it is told to, or else the open one", async () => {
  const at = await page(whyAndSo());
  const draft = newConversation(at);
  const untouched = draft();
  at.flow.configure({ knowledgeBases: ["book"] }, "s1");
  assert.deepEqual(at.open.knowledgeBases, ["book"]);
  assert.equal(draft(), untouched);

  at.flow.configure({ knowledgeBases: ["other"] });
  assert.deepEqual([at.open.knowledgeBases, draft().knowledgeBases], [["book"], ["other"]]);
  at.stop();
});

test("takes a blank learning path or mode for none", async () => {
  const at = await page(whyAndSo());
  const chosen = () => [at.open.masteryPathId, at.open.masterySessionMode];
  at.flow.change({ masteryPathId: " path ", masterySessionMode: " study " });
  assert.deepEqual(chosen(), ["path", "study"]);
  at.flow.change({ answerBy: null });
  assert.deepEqual(chosen(), ["path", "study"]);
  at.flow.change({ masteryPathId: " ", masterySessionMode: "" });
  assert.deepEqual(chosen(), [null, null]);
  at.stop();
});

const cancels = () => Socket.all.flatMap(({ commands }) => commands)
  .filter(({ type }) => type === "cancel_turn");
/** What the server says about a request to stop. */
const confirmStop = (accepted = true) => last().receive(0, "command_ack", {}, "", {
  command_type: "cancel_turn", command_id: cancels().at(-1)!.command_id, accepted,
  ...(accepted ? {} : { error_code: "turn_not_active" }),
});
const stopped = (seq: number) => last().receive(seq, "done", {
  status: "cancelled", user_message_id: 3, assistant_message_id: 4, parent_message_id: null,
});
const askUser = (seq: number) => last().receive(seq, "tool_result", {
  tool_call_id: "c", tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } },
});
/** The parent of what the turns that were started asked. */
const parents = () => Socket.all.flatMap(({ commands }) => commands)
  .flatMap(({ type, content, parent_message_id }) =>
    type === "start_turn" ? [[content, parent_message_id]] : []);

/** The question was reworded, the new version is being answered, and the student has gone back to
 *  the old one. */
async function backInOldVersion({ isNamed = true, ...over }: Parameters<typeof page>[1] & {
  isNamed?: boolean;
} = {}) {
  const at = await page(whyAndSo(), over);
  const isSent = at.flow.edit(1, "Why really?");
  await pass(1_000);
  if (isNamed) {
    last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
    last().receive(2, "content", {}, "Because");
  }
  at.flow.showVersion(null, 1);
  assert.equal(await isSent, true);
  const inView = () => at.open.messages.at(-1)!.content;
  return { ...at, get open() { return at.open; }, inView };
}

test("stops the other version, waits for its end, and asks below the one on screen", async () => {
  const at = await backInOldVersion();
  const sent = at.flow.send("Go on");
  at.flow.add({ content: "Later", send: ["Later"], steerable: false });
  await pass(1_000);
  assert.deepEqual(cancels().map(({ turn_id }) => turn_id), ["t1"]);
  confirmStop();
  await pass(1_000);
  assert.deepEqual(asked(), ["Why really?"]);
  stopped(3);
  await pass(1_000);

  assert.equal(await sent, true);
  assert.deepEqual(parents(), [["Why really?", null], ["Go on", 2]]);
  // What the other version had is still there.
  assert.equal(at.open.messages.some(({ content }) => content === "Because"), true);
  assert.deepEqual(at.problems, []);
  at.stop();
});

test("stops another version that waits for an answer, and gives it none", async () => {
  const at = await backInOldVersion();
  askUser(3);
  assert.equal(await at.flow.reply("The first"), false);
  const sent = at.flow.send("The first");
  await pass(0);
  confirmStop();
  stopped(4);
  await pass(1_000);

  assert.equal(await sent, true);
  assert.equal(Socket.all.flatMap(({ commands }) => commands)
    .some(({ type }) => type === "submit_user_reply"), false);
  assert.deepEqual(asked(), ["Why really?", "The first"]);
  at.stop();
});

test("stops another version that already waited when the page was opened", async () => {
  const at = await page([]);
  Object.assign(at.session, {
    status: "waiting_input", active_turns: [{ id: "t1", turn_id: "t1" }],
    messages: [...whyAndSo(), saved(3, "user", "Why really?", null)],
    preferences: { selected_branches: { null: 1 } },
  });
  await at.flow.reader.read("s1");
  await pass(1_000);
  askUser(1);
  assert.equal(at.open.isStreaming, false);
  const sent = at.flow.send("Go on");
  await pass(0);
  assert.equal(cancels().length, 1);
  confirmStop();
  stopped(2);
  await pass(1_000);

  assert.equal(await sent, true);
  assert.deepEqual(parents(), [["Go on", 2]]);
  at.stop();
});

test("stops a version that has just been asked once the server has named its turn", async () => {
  const at = await backInOldVersion({ isNamed: false });
  const sent = at.flow.send("Go on");
  await pass(1_000);
  assert.deepEqual(cancels(), []);
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  await pass(0);
  confirmStop();
  stopped(2);
  await pass(1_000);

  assert.equal(await sent, true);
  assert.deepEqual(asked(), ["Why really?", "Go on"]);
  at.stop();
});

test("goes on at once when the server has no such turn any more", async () => {
  const at = await backInOldVersion();
  const sent = at.flow.send("Go on");
  await pass(0);
  confirmStop(false);
  await pass(1_000);

  assert.equal(await sent, true);
  assert.deepEqual(asked(), ["Why really?", "Go on"]);
  at.stop();
});

for (const confirms of [true, false]) {
  test(`sends nothing when the other version ${confirms ? "does not end" : "is not confirmed to stop"
  }, and says so within 15 seconds`, async () => {
    const at = await backInOldVersion();
    const started = Date.now();
    let took = NaN;
    const sent = at.flow.send("Go on").then((isSent) => (took = Date.now() - started, isSent));
    await pass(0);
    if (confirms) confirmStop();
    await pass(20_000);

    assert.equal(await sent, false);
    assert.ok(took <= 15_000, `${took}`);
    assert.deepEqual(at.problems, [{ code: "otherVersionNotStopped", hasWords: true }]);
    assert.deepEqual(asked(), ["Why really?"]);
    at.stop();
  });
}

test("sends nothing for a student who has gone to another conversation or account", async () => {
  for (const leave of [newConversation, anotherAccount]) {
    const at = await backInOldVersion();
    const before = asked().length;
    const sent = at.flow.send("Go on");
    await pass(0);
    leave(at as never);
    if (leave === newConversation) {
      confirmStop();
      stopped(3);
    }
    await pass(20_000);

    assert.equal(await sent, false);
    assert.deepEqual(at.problems, []);
    assert.equal(asked().length, before);
    at.stop();
    updateRecoveryPrincipal({ enabled: false, authenticated: true });
  }
});

test("asks below the version it was sent from, whatever is on screen by then", async () => {
  const at = await backInOldVersion();
  const sent = at.flow.send("Go on");
  await pass(0);
  at.flow.showVersion(null, at.open.messages.find(({ content }) => content === "Why really?")!.id!);
  confirmStop();
  stopped(3);
  await pass(1_000);

  assert.equal(await sent, true);
  assert.deepEqual(parents().at(-1), ["Go on", 2]);
  const { messages } = buildVisiblePath(at.open.messages, at.open.selectedBranches);
  assert.deepEqual(messages.slice(0, 3).map(({ content }) => content), ["Why?", "So.", "Go on"]);
  at.stop();
});

test("stops once and sends once for two clicks", async () => {
  const at = await backInOldVersion();
  const sent = [at.flow.send("Go on"), at.flow.send("Go on")];
  await pass(0);
  confirmStop();
  stopped(3);
  await pass(1_000);

  assert.deepEqual(await Promise.all(sent), [true, false]);
  assert.equal(cancels().length, 1);
  assert.deepEqual(asked(), ["Why really?", "Go on"]);
  at.stop();
});

test("writes an answer again, and rewords a question, after stopping the other version", async () => {
  for (const again of ["regenerate", "answerAgain", "edit"] as const) {
    const at = await backInOldVersion();
    const done = again === "edit" ? at.flow.edit(1, "Why then?") : at.flow[again]();
    await pass(0);
    assert.equal(cancels().length, 1, again);
    confirmStop();
    stopped(3);
    await pass(1_000);

    const [{ type, message_id, content }] = last().commands;
    assert.deepEqual([type, message_id ?? content],
      again === "edit" ? ["start_turn", "Why then?"] : ["regenerate", 2]);
    at.stop();
    await done;
    Socket.all = [];
  }
});

test("tries a failed question again when there is no answer to write anew", async () => {
  const at = await page([]);
  await at.ask("Why?");
  // The server has not saved it.
  last().receive(1, "done", { status: "failed" });
  await pass(1_000);
  void at.flow.answerAgain();
  await pass(1_000);
  assert.deepEqual(asked(), ["Why?", "Why?"]);
  at.stop();
});

test("keeps a waiting message for the version it was written in", async () => {
  const at = await page(whyAndSo());
  const isSent = at.flow.edit(1, "Why really?");
  await pass(1_000);
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  assert.equal(await isSent, true);
  at.flow.add({ content: "Then?", send: ["Then?"], steerable: false });
  const waiting = () => describeOpenConversation(at.flow.conversations.get(), () => "en")
    .queuedMessages.map(({ content, isForOtherVersion }) => [content, Boolean(isForOtherVersion)]);
  assert.deepEqual(waiting(), [["Then?", false]]);
  at.flow.showVersion(null, 1);
  assert.deepEqual(waiting(), [["Then?", true]]);
  at.session.messages = [
    ...whyAndSo(), saved(3, "user", "Why really?", null), saved(4, "assistant", "Because.", 3),
  ];
  last().receive(2, "done", {
    status: "completed", user_message_id: 3, assistant_message_id: 4, parent_message_id: null,
  });
  await pass(1_000);
  assert.deepEqual(asked(), ["Why really?"]);
  assert.deepEqual(waiting(), [["Then?", true]]);

  at.flow.showVersion(null, 3);
  await pass(1_000);
  assert.deepEqual(asked(), ["Why really?", "Then?"]);
  assert.deepEqual(waiting(), []);
  at.stop();
});

for (const [kind, answer] of [
  ["answer to a practice question", { masteryAnswer: { question_id: "q", text: "Four" } }],
  ["skipped practice question", { masterySkip: { question_id: "q" } }],
] as const) {
  // Neither has a submission id to be recognised by.
  for (const reports of [true, false]) {
    test(`keeps what waits behind the ${kind} in its version, ${
      reports ? "saved" : "read again"}`, async () => {
      const at = await page([
        ...whyAndSo(), saved(3, "user", "Why really?", null), saved(4, "assistant", "Hm.", 3),
      ]);
      void at.flow.send("Four", undefined, undefined, undefined, answer);
      await pass(1_000);
      last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
      last().receive(2, "content", {}, "Right.");
      at.flow.add({ content: "Then?", send: ["Then?"], steerable: false });
      at.flow.showVersion(null, 1);
      at.session.preferences = { selected_branches: { null: 1 } };
      at.session.messages = [
        ...at.session.messages, saved(5, "user", "Four", 4), saved(6, "assistant", "Right.", 5),
      ];
      last().receive(3, "done", { status: "completed", ...(reports ? {
        user_message_id: 5, assistant_message_id: 6, parent_message_id: 4,
      } : {}) });
      await pass(1_000);
      const waiting = () => describeOpenConversation(at.flow.conversations.get(), () => "en")
        .queuedMessages.map(({ isForOtherVersion }) => Boolean(isForOtherVersion));
      assert.deepEqual([asked(), waiting()], [["Four"], [true]]);

      at.flow.showVersion(null, 3);
      await pass(1_000);
      assert.deepEqual([asked(), waiting()], [["Four", "Then?"], []]);
      at.stop();
    });
  }
}

test("tells its own answer from the same one given on another page in the first version", async () => {
  const at = await page([
    ...whyAndSo(), saved(3, "user", "Why really?", null), saved(4, "assistant", "Hm.", 3),
  ]);
  void at.flow.send("Four", undefined, undefined, undefined, {
    masteryAnswer: { question_id: "q", text: "Four" },
  });
  await pass(1_000);
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "content", {}, "Right.");
  at.flow.add({ content: "Then?", send: ["Then?"], steerable: false });
  at.flow.showVersion(null, 1);
  at.session.preferences = { selected_branches: { null: 1 } };
  at.session.messages = [
    ...at.session.messages, saved(5, "user", "Four", 4), saved(6, "assistant", "Right.", 5),
    saved(7, "user", "Four", 2), saved(8, "assistant", "Yes.", 7),
  ];
  last().receive(3, "done", { status: "completed" });
  await pass(1_000);
  assert.deepEqual(asked(), ["Four"]);

  at.flow.showVersion(null, 3);
  await pass(1_000);
  assert.deepEqual(asked(), ["Four", "Then?"]);
  at.stop();
});

test("says when the question a waiting message was written under is gone", async () => {
  const at = await page([
    ...whyAndSo(), saved(3, "user", "Why really?", null), saved(4, "assistant", "Hm.", 3),
  ]);
  at.flow.conversations.dispatch({ type: "STREAM_START", key: "s1", startedAt: 1 });
  at.flow.add({ content: "Then?", send: ["Then?"], steerable: false });
  const waiting = () => describeOpenConversation(at.flow.conversations.get(), () => "en")
    .queuedMessages.map(({ isForOtherVersion, isQuestionGone }) =>
      [Boolean(isForOtherVersion), Boolean(isQuestionGone)]);
  assert.deepEqual(waiting(), [[false, false]]);
  at.flow.showVersion(null, 1);
  assert.deepEqual(waiting(), [[true, false]]);
  at.flow.conversations.dispatch({
    type: "DELETE_TURN", key: "s1", messageId: 3,
  });
  assert.deepEqual(waiting(), [[false, true]]);
  at.stop();
});

for (const reports of [true, false]) {
  test(`waits for the end of a stopped version ${
    reports ? "that comes" : "that never comes"} after the connection was lost`, async () => {
    const at = await backInOldVersion();
    const sent = at.flow.send("Go on");
    await pass(0);
    confirmStop();
    await pass(0);
    last().drop();
    await pass(5_000);
    assert.deepEqual(asked(), ["Why really?"]);
    if (reports) stopped(3);
    await pass(12_000);

    assert.equal(await sent, reports);
    assert.deepEqual(asked(), ["Why really?", ...(reports ? ["Go on"] : [])]);
    assert.equal(at.problems.length, reports ? 0 : 1);
    if (!reports) {
      // Nothing holds it back for good.
      assert.equal(await Promise.race([at.flow.send("Go on"), pass(5_000).then(() => "late")]), true);
    }
    at.stop();
  });
}

test("speaks of what was written only when something was", async () => {
  for (const [act, hasWords] of [
    [(flow) => flow.send("Go on"), true],
    [(flow) => flow.edit(1, "Why then?"), true],
    [(flow) => flow.regenerate(), false],
    [(flow) => flow.answerAgain(), false],
    [(flow) => flow.send("Skip", undefined, undefined, undefined, {
      masterySkip: { question_id: "q" },
    }), false],
  ] as [(flow: Awaited<ReturnType<typeof page>>["flow"]) => Promise<unknown>, boolean][]) {
    const at = await backInOldVersion();
    void act(at.flow);
    await pass(16_000);
    assert.deepEqual(at.problems, [{ code: "otherVersionNotStopped", hasWords }]);
    at.stop();
  }
});

test("does not offer the running turn words that are for another version", async () => {
  const at = await backInOldVersion();
  at.flow.add({ content: "For the old one", send: ["For the old one"], steerable: true });
  await pass(1_000);
  assert.deepEqual(last().commands.map(({ type }) => type), ["start_turn"]);
  at.flow.showVersion(null, at.open.messages.find(({ content }) => content === "Why really?")!.id!);
  at.flow.add({ content: "For the new one", send: ["For the new one"], steerable: true });
  await pass(1_000);
  assert.deepEqual(last().commands.slice(1).map(({ content }) => content), ["For the new one"]);
  at.stop();
});

test("keeps another wording that was not sent because the student had left", async () => {
  const at = await backInOldVersion();
  const isSent = at.flow.edit(1, "Why then?");
  await pass(0);
  newConversation(at);
  confirmStop();
  stopped(3);
  await pass(1_000);

  assert.equal(await isSent, false);
  assert.deepEqual(at.problems, [{ code: "editNotSent", title: "Limits" }]);
  await at.flow.reader.read("s1");
  const unsent = () => describeOpenConversation(at.flow.conversations.get(), () => "en").unsentEdit;
  assert.deepEqual([unsent()?.questionId, unsent()?.text], [1, "Why then?"]);
  at.flow.forgetEdit();
  assert.equal(unsent(), null);
  at.stop();
});

test("forgets the wording that was not sent once the question is reworded again", async () => {
  const at = await page(whyAndSo());
  at.flow.conversations.dispatch({
    type: "SET_UNSENT_EDIT", key: "s1", edit: { questionId: 1, text: "Why then?" },
  });
  const isSent = at.flow.edit(1, "Why really?");
  await pass(1_000);
  assert.equal(await isSent, true);
  assert.equal(at.open.unsentEdit, null);
  at.stop();
});

test("says so when the server does not answer in time, and asks again only when told to", async () => {
  let asks = 0;
  const signals: (AbortSignal | undefined)[] = [];
  const at = await page([]);
  await at.ask("Why?");
  last().receive(1, "done", { status: "failed", user_message_id: 1, assistant_message_id: 2 });
  await pass(1_000);
  const real = at.reads.answer;
  at.reads.answer = (_, signal) => {
    asks += 1;
    signals.push(signal);
    return new Promise(() => {});
  };
  void at.flow.retryFailed();
  void at.flow.retryFailed();
  await pass(29_000);
  assert.deepEqual([asks, at.problems.length], [1, 0]);
  await pass(1_100);
  assert.equal(at.problems.length, 1);
  assert.equal(signals[0]?.aborted, true);
  at.reads.answer = () => (asks += 1, real("s1"));
  await at.flow.retryFailed();
  assert.ok(asks > 1);
  at.stop();
});

test("does not go back to a conversation to delete a question that has no saved id yet", async () => {
  const at = await page([]);
  await at.ask("Why?");
  // The turn does not say what it saved.
  last().receive(1, "done", { status: "completed" });
  const slow = pending<SessionDetail>();
  at.reads.answer = () => slow.promise;
  const deleted = at.flow.deleteQuestion(at.open.messages[0].id!);
  const draft = newConversation(at);
  const [{ client_submission_id }] = last().commands;
  at.session.messages = whyAndSo().map((message) =>
    message.id === 1 ? { ...message, metadata: { client_submission_id } } : message);
  slow.resolve(at.session);
  await pass(0);

  assert.deepEqual((await deleted).deletedMessageIds, [1]);
  assert.equal(at.flow.conversations.get().selectedKey, draft().key);
  at.stop();
});

const reportText = "# Filters\n\n## 1. A\n\na\n\n## 2. B\n\nb\n\n## 3. C\n\nc.";
/** A page on which the student confirms the outline of a research. */
async function researchPage() {
  const outline = {
    ...saved(2, "assistant", "1. Poles", 1), capability: "deep_research",
    events: [{
      type: "result", source: "", stage: "", content: "", timestamp: 1, metadata: {
        outline_preview: true, topic: "Filters", sub_topics: [{ title: "Poles", overview: "" }],
      },
    }],
  } as unknown as SessionMessage;
  const at = await page([{ ...saved(1, "user", "Filters", null), capability: "deep_research" }, outline]);
  const list = createMessageList();
  return {
    at,
    async confirm() {
      const requestSnapshot = at.open.messages[0].requestSnapshot!;
      void at.flow.send("Filters", [], { confirmed_outline: [] }, undefined, {
        displayUserMessage: false, persistUserMessage: false,
        requestSnapshotOverride: {
          ...requestSnapshot, content: "Filters", capability: "deep_research",
        },
      });
      await pass(300);
    },
    /** The state of the answer and of the card in it, and that of the card in the old interface. */
    shown() {
      const messages = list(at.open);
      const [, answer] = messages;
      const card = answer.parts.find((part) => part.kind === "research");
      const { messages: path } = buildVisiblePath(at.open.messages, at.open.selectedBranches);
      const report = [...buildDeepResearchMerge(path).followupIndices].at(-1);
      return [messages.length, answer.state, card?.state, answer.text,
        report === undefined ? "editing" : researchFollowupStatus(path[report].events)];
    },
  };
}
const finishReport = (socket: Socket, seq: number, turn_id: string) => {
  socket.receive(seq, "result", { response: reportText }, "", { turn_id });
  socket.receive(seq + 1, "done", {
    status: "completed", user_message_id: null, assistant_message_id: 3, parent_message_id: 2,
  }, "", { turn_id });
};

test("shows a report as done once it is written, before the conversation is read again", async () => {
  const { at, confirm, shown } = await researchPage();
  assert.deepEqual(shown(), [2, "done", "editing", "1. Poles", "editing"]);
  await confirm();
  assert.deepEqual(shown(), [2, "writing", "researching", "", "researching"]);
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "stage_start", {}, "", { stage: "researching" });
  finishReport(last(), 3, "t1");
  await pass(0);
  assert.deepEqual(shown(), [2, "done", "done", reportText, "done"]);
  at.stop();
});

test("shows a report as done that came after the page had given it up", async () => {
  const { at, confirm, shown } = await researchPage();
  await confirm();
  const first = last();
  first.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  first.receive(2, "stage_start", {}, "", { stage: "researching" });
  Socket.reachable = false;
  first.drop();
  await pass(210_000);
  assert.deepEqual(shown(), [2, "failed", "failed", "", "failed"]);
  Socket.reachable = true;
  await pass(10_000);
  finishReport(last(), 3, "t1");
  await pass(0);
  assert.deepEqual(shown(), [2, "done", "done", reportText, "done"]);
  at.stop();
});

test("puts a report that is tried again from its outline in the place of the failed one", async () => {
  const { at, confirm, shown } = await researchPage();
  await confirm();
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "error", { turn_terminal: true, status: "failed" }, "No model.");
  last().receive(3, "done", { status: "failed" });
  await pass(200);
  assert.deepEqual(shown(), [2, "failed", "failed", "", "failed"]);
  await confirm();
  assert.deepEqual(shown(), [2, "writing", "researching", "", "researching"]);
  last().receive(1, "session", { session_id: "s1", turn_id: "t2" }, "", { turn_id: "t2" });
  finishReport(last(), 2, "t2");
  await pass(0);
  assert.deepEqual(shown(), [2, "done", "done", reportText, "done"]);
  at.stop();
});

/** A page whose turn is over just before the network goes, with a message waiting behind it. */
async function pageGoingOffline(server: Partial<ConversationServer> = {}) {
  const at = await page([saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)], {
    server: { supportsSubmissionReplacement: async () => true, ...server },
  });
  await at.ask("And then?");
  const socket = last();
  socket.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  at.flow.add({ content: "Next", send: ["Next"], steerable: false });
  Socket.reachable = false;
  socket.receive(2, "done", {
    status: "completed", user_message_id: 3, assistant_message_id: 4, parent_message_id: 2,
  });
  return at;
}

test("sends a waiting message once the network is back after a few seconds", async () => {
  const at = await pageGoingOffline();
  await pass(6_000);
  assert.deepEqual([at.open.isStreaming, at.problems], [true, []]);
  Socket.reachable = true;
  await pass(1_500);
  assert.deepEqual(asked(), ["And then?", "Next"]);
  assert.deepEqual(at.problems, []);
  at.stop();
});

for (const does of ["rewords it", "tries it again", "asks something else"]) {
  test(`marks what never left as unsent, and goes on when the student ${does} later`, async () => {
    const replaced: Json[] = [];
    const at = await pageGoingOffline({
      replaceSubmission: async (_, request) => {
        replaced.push(request as Json);
        return { turn: { id: "t2" } } as SubmissionReplacementReceipt;
      },
    });
    const before = Socket.all.length;
    await pass(20_000);
    const attempts = Socket.all.length - before;
    assert.ok(attempts >= 10 && attempts <= 20, `${attempts} attempts`);
    assert.deepEqual(at.problems, [{ code: "unreachable", turnEnded: true }]);
    const { id, content, failedSubmission } = at.open.messages.at(-1)!;
    assert.deepEqual([content, failedSubmission], ["Next", true]);
    assert.deepEqual(asked(), ["And then?"]);

    Socket.reachable = true;
    await pass(5_000);
    if (does === "tries it again") void at.flow.retryUnsent(id!);
    else if (does === "asks something else") void at.flow.send("Else");
    else void at.flow.edit(id!, "Better");
    await pass(1_000);
    if (does === "rewords it") {
      assert.deepEqual(replaced.map((request) => request.content), ["Better"]);
      assert.equal(last().commands.at(-1)!.type, "subscribe_turn");
    } else assert.deepEqual(asked(), ["And then?", does === "tries it again" ? "Next" : "Else"]);
    assert.equal(at.open.isStreaming, true);
    assert.equal(at.problems.length, 1);
    at.stop();
  });
}

for (const [does, ms] of [["is asked about", 210_000], ["had a message withdrawn", 15_000]] as const) {
  test(`finishes an answer that ${does} while the network was away`, async () => {
    const at = await page([]);
    await at.ask("Why?");
    const socket = last();
    socket.receive(1, "session", { session_id: "s1", turn_id: "t1" });
    socket.receive(2, "content", {}, "Because ");
    if (ms < 100_000) {
      at.flow.add({ content: "Next", send: ["Next"], steerable: true });
      await pass(100);
    }
    Socket.reachable = false;
    socket.drop();
    if (ms < 100_000) at.flow.withdraw(at.open.queuedMessages![0].id);
    await pass(ms);
    Socket.reachable = true;
    await pass(10_000);

    const again = last();
    const resumed = again.commands.find(({ type }) => type === "resume_from");
    assert.deepEqual([resumed?.turn_id, resumed?.seq], ["t1", 2]);
    again.receive(3, "content", {}, "it is.");
    again.receive(4, "done", {
      status: "completed", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
    });
    await pass(0);
    assert.deepEqual([at.open.messages.at(-1)!.content, at.open.status, at.open.isStreaming],
      ["Because it is.", "completed", false]);
    at.stop();
  });
}

test("does not send a message that was stopped before it left with the next one", async () => {
  const at = await page([]);
  Socket.reachable = false;
  await at.ask("First");
  await pass(300);
  Socket.reachable = true;
  void at.flow.stop();
  void at.flow.send("Second");
  await pass(3_000);
  assert.deepEqual(asked(), ["Second"]);
  at.stop();
});

/** Works out by itself what a question is sent with. */
const ownSettings = (enabled = ["reason"]) => ({
  turnSettings: { readStudentTools: async () => ({ enabled, canSearchWeb: true }) },
});
const started = () => Socket.all.flatMap(({ commands }) => commands)
  .filter(({ type }) => type === "start_turn");

test("a waiting question goes to the tutor of the mode it is sent in", async () => {
  const at = await page([], ownSettings());
  at.flow.conversations.dispatch({
    type: "CONFIGURE_SESSION", key: "s1",
    configuration: {
      workspaceMode: "mastery_path", masterySessionMode: "outline", masteryPathId: "old",
    },
  });
  await at.ask("Plan it");
  await pass(100);
  const socket = last();
  socket.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  at.flow.add({ content: "Next", send: ["Next"], steerable: false });
  // The tutor goes on to teaching by itself.
  socket.receive(2, "session_meta", { mastery_session_mode: "study" });
  socket.receive(3, "content", {}, "Planned.");
  socket.receive(4, "done", {
    status: "completed", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
  });
  await pass(500);
  assert.deepEqual(
    started().map((command) => [command.content, command.capability, command.mastery_session_mode,
      "mastery_path_id" in command]),
    [["Plan it", "mastery_path", "outline", false], ["Next", "tm_mastery", "study", false]]);
  at.stop();
});

test("a reworded question leaves the course path to the server as well", async () => {
  const question = {
    ...saved(1, "user", "Why?", null), metadata: { request_snapshot: {
      content: "Why?", capability: "tm_mastery", workspaceMode: "mastery_path",
      masteryPathId: "old", masterySessionMode: "study", enabledTools: [],
    } },
  };
  const at = await page([question, saved(2, "assistant", "So.", 1)], ownSettings());
  void at.flow.edit(1, "Why not?");
  await pass(300);
  const [command] = started();
  assert.deepEqual([command.content, command.capability, "mastery_path_id" in command],
    ["Why not?", "tm_mastery", false]);
  at.stop();
});

test("an unsent question that left the tools to the student goes out again the same", async () => {
  const at = await page([], {
    turnSettings: { readStudentTools: () => Promise.reject(new Error("down")) },
  });
  at.flow.change({ webSearch: true });
  Socket.reachable = false;
  await at.ask("Why?");
  await pass(60_000);
  Socket.reachable = true;
  const [row] = at.open.messages;
  assert.ok(row.failedSubmission);
  Socket.all = [];
  // Read back from the browser, as after loading the page again.
  at.flow.conversations.dispatch({ type: "RESET_ACCOUNT" });
  await at.flow.reader.read("s1");
  const back = at.open.messages[0];
  assert.equal(back.requestSnapshot?.enabledTools, null);
  void at.flow.retryUnsent(back.id!);
  await pass(500);
  assert.deepEqual(started().map(({ content, tools }) => [content, tools]), [["Why?", null]]);
  at.stop();
});

const never = { turnSettings: { readStudentTools: () => new Promise<never>(() => {}) } };
const unsentCopies = () => readFailedSubmissions("s1").map(({ content }) => content);

test("a question shows and is kept at once, whether the student's tools are known or not", async () => {
  const at = await page([], never);
  void at.flow.send("Why?");
  assert.deepEqual(at.open.messages.map(({ content }) => content), ["Why?", ""]);
  assert.deepEqual(unsentCopies(), ["Why?"]);
  // The page is closed.
  at.stop();
  const again = await page([]);
  assert.deepEqual(
    again.open.messages.map(({ content, failedSubmission }) => [content, failedSubmission]),
    [["Why?", true]]);
  again.stop();
});

test("a question stopped before it could go is not sent, and stays as unsent", async () => {
  const at = await page([], never);
  void at.flow.send("Why?");
  await at.flow.stop();
  await pass(5_000);
  assert.deepEqual(started(), []);
  assert.deepEqual(at.open.messages.map(({ content, failedSubmission }) =>
    [content, failedSubmission]), [["Why?", true]]);
  assert.deepEqual(unsentCopies(), ["Why?"]);
  at.stop();
});

test("the student's tools are read when a conversation opens, and again with each question", async () => {
  let enabled = ["reason"];
  const at = await page([], {
    turnSettings: { readStudentTools: async () => ({ enabled, canSearchWeb: true }) },
  });
  await pass(0);
  enabled = ["brainstorm"];
  for (const [index, text] of ["One", "Two"].entries()) {
    await at.ask(text);
    last().receive(1, "done", {
      status: "completed", user_message_id: 2 * index + 1, assistant_message_id: 2 * index + 2,
    }, "", { turn_id: `t${index}` });
    await pass(200);
  }
  assert.deepEqual(started().map(({ tools }) => tools), [["reason"], ["brainstorm"]]);
  at.stop();
});

test("the tools of one account are not sent for the next", async () => {
  let isDown = false;
  const at = await page([], {
    turnSettings: {
      readStudentTools: async () => {
        if (isDown) throw new Error("down");
        return { enabled: ["reason"], canSearchWeb: true };
      },
    },
  });
  await pass(0);
  isDown = true;
  anotherAccount(at);
  await at.ask("Mine");
  assert.deepEqual(started().map(({ tools }) => tools), [null]);
  at.stop();
});

test("back from the settings, and for the next account, the first question has the new tools", async () => {
  let enabled = ["reason"];
  const at = await page([], {
    turnSettings: { readStudentTools: async () => ({ enabled, canSearchWeb: true }) },
  });
  await pass(0);
  at.stop();
  enabled = ["brainstorm"];
  const leave = at.flow.start();
  await pass(0);
  await at.ask("Mine");
  enabled = ["paper_search"];
  anotherAccount(at);
  await pass(0);
  await at.ask("Theirs");
  assert.deepEqual(started().map(({ tools }) => tools),
    [["brainstorm"], ["paper_search", "web_search"]]);
  leave();
});

test("looking up a failed question does not bring its conversation back on screen", async () => {
  const at = await page([]);
  await at.ask("Why?");
  Socket.reachable = false;
  last().drop();
  await pass(60_000);
  Socket.reachable = true;
  assert.equal(at.open.status, "failed");
  const session = { ...at.session, messages: [
    { ...saved(1, "user", "Why?", null),
      metadata: { client_submission_id: at.open.messages[0].failedSubmissionId } },
    saved(2, "assistant", "So.", 1),
  ] };
  let answer = (_: SessionDetail) => {};
  let reads = 0;
  at.reads.answer = () => {
    reads += 1;
    return reads === 1 ? Promise.resolve(session)
      : new Promise((resolve) => void (answer = resolve));
  };
  const retry = at.flow.retryFailed();
  await pass(0);
  assert.equal(reads, 2);
  const other = at.flow.startConversation();
  answer(session);
  await retry;
  await pass(0);
  assert.equal(at.flow.conversations.get().selectedKey, other);
  // What was read is there when the student goes back.
  assert.deepEqual(at.open.messages.map(({ content }) => content), ["Why?", "So."]);
  at.stop();
});
