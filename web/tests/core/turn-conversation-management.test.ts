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