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