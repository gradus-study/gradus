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