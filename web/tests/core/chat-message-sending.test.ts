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



test("nothing done in an old conversation reaches the open one, or the server", async () => {
  const asked: string[] = [];
  const note = (name: string) => async () => {
    asked.push(name);
    throw new Error(name);
  };
  const { chat, leave, problems, rows } = await open("s3", {
    server: {
      updateBranchSelection: note("branch"), updateSessionTitle: note("title"),
      deleteMessage: note("delete"), getMessageTrace: note("steps"),
    },
    turnSettings: { changeLearningMode: note("mode") },
  });
  // The same rows, so that whatever got through would do something there.
  rows.s2 = detail("s2", twoVersions, learning());
  const old = chat.open("s3");
  const at = chat.open("s2");
  await pass(0);
  const shown = () => [at.messages.get(), at.status.get(), at.settings.get()];
  const before = shown();
  // Both conversations have it under this key.
  const key = keyOf(at, "Why not?");
  const question = { key: "k", intro: "", questions: [], answers: [], state: "open" } as const;
  const results = [
    old.ask({ text: "Lost" }), old.editQuestion(key, "Lost"), old.deleteQuestion(key),
    old.sendUnsent(key), old.discardUnsent(key), old.replyToTutor({ ...question, questions: [], answers: [] }, []),
    old.answerPractice("q", "4"), old.skipPractice("q", "Skip"), old.switchLearningMode("review"),
    old.startResearch(`answer:${key}`, poles), old.stop(), old.answerAgain(), old.rename("Lost"),
    old.showSteps(`answer:${key}`),
  ];
  old.takeBack("w");
  old.forgetEdit();
  old.showVersion(1);
  old.hideSteps(`answer:${key}`);
  old.change({ persona: "lost", webSearch: false });
  old.tookReturned();
  await pass(1_000);
  assert.deepEqual(await Promise.all(results), [
    nothing, false, false, false, false, "gone", false, false, false, false,
    undefined, undefined, undefined, undefined,
  ]);
  shown().forEach((value, index) => assert.equal(value, before[index]));
  assert.deepEqual([asked, problems, Socket.all.length], [[], [], 0]);
  leave();
});


test("asks a question with its files, and has it unsent when the server refuses", async () => {
  const { at, leave, problems } = await open();
  assert.deepEqual(await at.ask({ text: "  " }), nothing);
  assert.deepEqual(await at.ask({ text: "And this?", files: [file] }), all);
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([command.content, command.parent_message_id, command.tools,
    (command.attachments as Json[]).length], ["And this?", 2, ["reason"], 1]);
  refuse();
  assert.deepEqual(problems, [refusal]);
  const unsent = at.messages.get().at(-1)!;
  assert.deepEqual([unsent.text, unsent.state, phase(at)], ["And this?", "unsent", "idle"]);
  leave();
});


test("what comes while a question is on its way waits, and is not sent beside it", async () => {
  const { at, leave } = await open();
  const taken = [at.ask({ text: "One" }), at.ask({ text: "Two" })];
  assert.equal(phase(at), "sending");
  assert.deepEqual(await Promise.all(taken), [all, all]);
  await pass(500);
  assert.deepEqual(started(), ["One"]);
  assert.deepEqual(at.status.get().waiting.map(({ text, state }) => [text, state]),
    [["Two", "waiting"]]);
  // With a file it cannot be read by the running turn.
  assert.deepEqual(await at.ask({ text: "Three", files: [file] }), all);
  named();
  await pass(200);
  assert.deepEqual(commands("user_input").map(({ content }) => content), ["Two"]);
  const [two, three] = at.status.get().waiting;
  at.takeBack(two.id);
  assert.deepEqual(at.status.get().waiting.map(({ id }) => id), [three.id]);
  assert.equal(commands("user_input").at(-1)!.withdraw, two.id);
  done(2);
  await pass(500);
  assert.deepEqual(started(), ["One", "Three"]);
  leave();
});


test("a message goes back to the composer when its files are refused, and from there on", async () => {
  // One that was not an edit goes on below, and one that was takes the place of its question.
  for (const isEdit of [false, true]) {
    Socket.all = [];
    const again = await open("s3");
    const question = keyOf(again.at, "Why not?");
    if (isEdit) await again.at.editQuestion(question, "Look");
    else await again.at.ask({ text: "Look", files: [file] });
    await pass(200);
    refuse("attachment_unavailable", { attachments: [{ id: "f1" }] });
    assert.deepEqual(again.at.status.get().returned, {
      text: "Look", files: [], refused: isEdit ? [] : ["notes.pdf"], ...(isEdit ? { edits: question } : {}),
    });
    again.at.tookReturned();
    assert.equal(again.at.status.get().returned, null);
    await again.at.ask({ text: "Look again" });
    await pass(200);
    const sent = commands("start_turn").at(-1)!;
    assert.deepEqual([sent.content, sent.edited_message_id ?? null, sent.parent_message_id],
      ["Look again", isEdit ? 3 : null, isEdit ? null : 4]);
    again.leave();
  }
});


test("a message that waited comes back when its files do not arrive", async () => {
  const { at, leave, problems } = await open("s1", { server: { uploadInlineFiles: down } });
  await at.ask({ text: "One" });
  await pass(200);
  named();
  const files = [{ type: "file", filename: "old.png", mime_type: "image/png", base64: "AA==" }];
  assert.deepEqual(await at.ask({ text: "Look", files }), all);
  done(2);
  await pass(500);
  assert.deepEqual(problems, [{ code: "filesNotUploaded" }]);
  assert.deepEqual(at.status.get().returned, { text: "Look", files, refused: null });
  assert.deepEqual([started(), at.status.get().waiting], [["One"], []]);
  leave();
});


test("messages that come back one after another are all there", async () => {
  const { at, leave } = await open("s1", { server: { uploadInlineFiles: down } });
  await at.ask({ text: "One" });
  await pass(200);
  named();
  const files = ["a", "b"].map((filename) => ({
    type: "file", filename, mime_type: "image/png", base64: "AA==",
  }));
  await at.ask({ text: "Look", files: [files[0]] });
  await at.ask({ text: "And here", files: [files[1]] });
  done(2);
  await pass(1_000);
  assert.deepEqual(at.status.get().returned, { text: "Look\nAnd here", files, refused: null });
  leave();

  Socket.all = [];
  const { at: other, leave: leaveOther } = await open("s3");
  const question = keyOf(other, "Why not?");
  for (const words of ["First", "First", "Second"]) {
    await other.editQuestion(question, words);
    await pass(200);
    refuse("attachment_unavailable");
  }
  assert.deepEqual(other.status.get().returned,
    { text: "First\nSecond", files: [], refused: [], edits: question });
  // Not all of it is about that question now.
  await other.ask({ text: "Third", files: [file] });
  await pass(200);
  refuse("attachment_unavailable", { attachments: [{ id: "f1" }] });
  assert.deepEqual(other.status.get().returned,
    { text: "First\nSecond\nThird", files: [], refused: ["notes.pdf"] });
  leaveOther();
});


test("what came back goes where it was to go only once, and not when that is dropped", async () => {
  for (const isDropped of [false, true]) {
    Socket.all = [];
    const { at, leave } = await open("s3");
    await at.editQuestion(keyOf(at, "Why not?"), "Look");
    await pass(200);
    refuse("attachment_unavailable");
    at.tookReturned();
    if (isDropped) at.forgetEdit();
    await at.ask({ text: "Look again" });
    await pass(200);
    last().receive(1, "session", { session_id: "s3", turn_id: "t1" }, "", { session_id: "s3" });
    last().receive(2, "done", {
      status: "completed", user_message_id: 5, assistant_message_id: 6,
      parent_message_id: isDropped ? 4 : null,
    }, "", { session_id: "s3" });
    await at.ask({ text: "And then?" });
    await pass(200);
    assert.deepEqual(commands("start_turn").slice(1).map((command) => command.edited_message_id ?? null),
      [isDropped ? null : 3, null]);
    leave();
  }
});