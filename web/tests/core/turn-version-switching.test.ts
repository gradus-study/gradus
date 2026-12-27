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