// MIT-licensed project file (not derived from DeepTutor sources).
// What a student can do in the open conversation. Each of it is also tried in one that is not open
// any more, and with a server that refuses it.
import assert from "node:assert/strict";

import { test } from "node:test";


import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";

import { ApiError } from "../../core/http/errors";

import { isAskUserAnswer } from "../../core/turn/ask-user-state";

import type { TutorQuestion } from "../../core/turn/messages";

import type {
  MessageTracePage, SessionDetail, SessionMessage,
} from "../../core/turn/session-message";

import type { Taken } from "../../core/turn/conversation";

import {
  commands, detail, page, phase, talk, texts, twoVersions, type Conversation,
} from "./chat-page";

import { last, pass, saved, Socket, standInBrowser, type Json } from "./stand-ins";
import * as support from "../helpers/chat-operations-support";
const nothing = support.nothing;
const all = support.all;
const file = support.file;
const open = support.open;
const started = support.started;
const named = support.named;
const done = support.done;
const refuse = support.refuse;
const acknowledge = support.acknowledge;
const down = support.down;
const refusal = support.refusal;
const asksBack = support.asksBack;
const asksTutor = support.asksTutor;
const keyOf = support.keyOf;
const card = support.card;
const withEvent = support.withEvent;
const learning = support.learning;
const outline = support.outline;
const poles = support.poles;
const waitingVersion = support.waitingVersion;
const reworded = support.reworded;
const waiting = support.waiting;
const resolved = support.resolved;
const other = support.other;
const outcomes = support.outcomes;
const answeredWith = support.answeredWith;



test("a wording that came back is forgotten with the version or the question it was for", async () => {
  for (const isDeleted of [false, true]) {
    Socket.all = [];
    const { at, leave, rows } = await reworded({ server: { deleteMessage: async () =>
      ({ detachedThreadIds: [], deletedMessageIds: [3, 4] }) } });
    rows.s3 = detail("s3", talk);
    if (isDeleted) assert.equal(await at.deleteQuestion(keyOf(at, "Why not?")), true);
    else {
      at.showVersion(1);
      at.showVersion(3);
    }
    await at.ask({ text: "Something else" });
    await pass(200);
    const sent = commands("start_turn").at(-1)!;
    assert.deepEqual([sent.content, sent.edited_message_id ?? null], ["Something else", null]);
    leave();
  }
});


test("a wording that came back knows a question the page has no saved id for", async () => {
  const { at, chat, leave, rows } = await open();
  await at.ask({ text: "And then?" });
  await pass(200);
  named();
  // The end of the turn does not arrive, so the page does not learn the ids.
  void at.stop();
  await pass(0);
  acknowledge("cancel_turn");
  await pass(20_000);
  const { client_submission_id } = commands("start_turn")[0];
  rows.s1 = detail("s1", [...talk,
    { ...saved(3, "user", "And then?", 2), metadata: { client_submission_id } }]);
  const question = keyOf(at, "And then?");
  assert.equal(at.messages.get().find(({ key }) => key === question)!.id, null);
  assert.equal(await at.editQuestion(question, "Look"), true);
  await pass(200);
  refuse("attachment_unavailable");
  assert.equal(at.status.get().returned?.edits, question);
  at.tookReturned();
  assert.equal(at.status.get().rewording, question);
  await at.ask({ text: "Look again" });
  await pass(200);
  const sent = commands("start_turn").at(-1)!;
  assert.deepEqual([sent.content, sent.edited_message_id], ["Look again", 3]);
  assert.equal(at.status.get().rewording, null);
  // The second time it is still known.
  refuse("attachment_unavailable");
  assert.equal(at.status.get().returned?.edits, question);
  at.tookReturned();
  assert.equal(at.status.get().rewording, question);
  chat.open("s2");
  leave();
});


test("words for two questions in the composer take the place of none", async () => {
  const { at, leave } = await open("s1", {}, { s1: detail("s1",
    [...talk, saved(3, "user", "Why not?", 2), saved(4, "assistant", "Hm.", 3)]) });
  const send = [
    () => at.editQuestion(keyOf(at, "Why?"), "Look"),
    () => at.editQuestion(keyOf(at, "Why not?"), "And here"),
  ];
  const rewording = [];
  for (const once of send) {
    await once();
    await pass(200);
    refuse("attachment_unavailable");
    at.tookReturned();
    rewording.push(at.status.get().rewording);
  }
  assert.deepEqual(rewording, [keyOf(at, "Why?"), null]);
  leave();
});


test("tells which question the words in the composer are for", async () => {
  for (const leaves of ["forget", "version", "conversation"]) {
    Socket.all = [];
    const { at, chat, leave } = await reworded();
    assert.equal(at.status.get().rewording, keyOf(at, "Why not?"));
    if (leaves === "forget") at.forgetEdit();
    if (leaves === "version") at.showVersion(1);
    if (leaves === "conversation") chat.open("s2");
    const now = leaves === "conversation" ? chat.open("s3") : at;
    assert.equal(now.status.get().rewording, null, leaves);
    leave();
  }
});


test("a wording that came back does not wait behind something else", async () => {
  const { at, leave } = await reworded();
  const again = at.answerAgain();
  assert.deepEqual(await at.ask({ text: "Look again" }), nothing);
  assert.deepEqual(at.status.get().waiting, []);
  await pass(200);
  refuse("regenerate_busy");
  await again;
  await at.ask({ text: "Look again" });
  await pass(200);
  assert.equal(commands("start_turn").at(-1)!.edited_message_id, 3);
  leave();
});


test("what came back in one conversation stays when something does in another", async () => {
  const { at, chat, leave } = await open("s1", { server: { uploadInlineFiles: down } });
  await at.ask({ text: "Look", files: [file] });
  await pass(200);
  refuse("attachment_unavailable");
  const other = chat.open("s2");
  await pass(0);
  await other.ask({ text: "There", files: [file] });
  await pass(200);
  last().receive(0, "protocol_error", {}, "", { session_id: "s2",
    error_code: "attachment_unavailable", message: "Not now.", retryable: true });
  assert.equal(other.status.get().returned?.text, "There");
  other.tookReturned();
  assert.equal(chat.open("s1").status.get().returned?.text, "Look");
  leave();
});


test("no question is deleted while another is on its way", async () => {
  let arrive = () => {};
  const { at, leave } = await open("s1", { server: {
    uploadInlineFiles: () => new Promise((resolve) => void (arrive = () => resolve([file]))),
  } });
  const taken = at.ask({ text: "Look", files: [{ type: "file", base64: "AA==" }] });
  assert.equal(await at.deleteQuestion(keyOf(at, "Why?")), false);
  arrive();
  assert.deepEqual([await taken, texts(at).slice(0, 2)], [all, ["Why?", "So."]]);
  leave();
});


test("a wording that came back and was left again still knows its question", async () => {
  let fail = () => {};
  const { at, chat, leave } = await open("s3", { server: {
    uploadInlineFiles: () => new Promise((_, reject) => void (fail = () => reject(new Error("down")))),
  } }, { s3: detail("s3", twoVersions.map((row) => row.id === 3
    ? { ...row, metadata: { client_submission_id: "sub" } } : row)) });
  const question = keyOf(at, "Why not?");
  await at.editQuestion(question, "Look");
  await pass(200);
  refuse("attachment_unavailable");
  at.tookReturned();
  const files = [{ type: "file", base64: "AA==" }];
  const taken = at.ask({ text: "Look again", files });
  chat.open("s2");
  const back = chat.open("s3");
  await pass(0);
  assert.equal(back.status.get().returned, null);
  fail();
  assert.deepEqual(await taken, nothing);
  await pass(0);
  assert.deepEqual(back.status.get().returned,
    { text: "Look again", files, refused: null, edits: question });
  leave();
});


test("an old question of the tutor in another version is not answered by a new message", async () => {
  const { at, leave, notices } = await open("s1", {},
    { s1: detail("s1", [talk[0], withEvent(talk[1], "tool_result", asksBack)]) });
  await at.editQuestion(keyOf(at, "Why?"), "Why really?");
  await pass(200);
  named();
  at.showVersion(1);
  void at.ask({ text: "Go on" });
  await pass(200);
  assert.deepEqual([commands("submit_user_reply").length, commands("cancel_turn").length], [0, 1]);
  acknowledge("cancel_turn");
  done(2, 3, { status: "cancelled", parent_message_id: null });
  await pass(500);
  assert.deepEqual(started(), ["Why really?", "Go on"]);
  assert.equal(notices.some(({ code }) => code === "sentAsMessage"), false);
  leave();
});


test("nothing that waited is there for another account", async () => {
  // Nobody has to hear about an answer of the last one either.
  for (const isReply of [false, true]) {
    Socket.all = [];
    const { at, chat, leave, problems } = await (isReply ? waiting() : waitingVersion());
    const taken = at.ask({ text: "Mine" });
    await pass(0);
    if (!isReply) {
      chat.open("s2");
      await pass(16_000);
      assert.equal(chat.open("s1").status.get().returned?.text, "Mine");
    }
    updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: `other${isReply}` });
    await pass(200_000);
    assert.deepEqual(await taken, nothing);
    assert.equal(chat.open("s1").status.get().returned, null);
    assert.equal(problems.some(({ code }) => code === "replyUnconfirmed"), false);
    leave();
  }
});