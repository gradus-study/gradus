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
import * as support from "../helpers/turn-flow-support";
const page = support.page;
const anotherAccount = support.anotherAccount;
const asked = support.asked;
const stoppedHalfway = support.stoppedHalfway;
const inline = support.inline;
const pending = support.pending;
const refuse = support.refuse;
const newConversation = support.newConversation;
const whyAndSo = support.whyAndSo;
const cancels = support.cancels;
const confirmStop = support.confirmStop;
const stopped = support.stopped;
const askUser = support.askUser;
const parents = support.parents;
const backInOldVersion = support.backInOldVersion;
const reportText = support.reportText;
const researchPage = support.researchPage;
const finishReport = support.finishReport;
const pageGoingOffline = support.pageGoingOffline;
const ownSettings = support.ownSettings;
const started = support.started;
const never = support.never;
const unsentCopies = support.unsentCopies;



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