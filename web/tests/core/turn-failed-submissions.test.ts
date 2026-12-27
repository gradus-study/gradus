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