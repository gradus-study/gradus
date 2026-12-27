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



test("words written for a conversation that was left while they waited are there again", async () => {
  const { at, chat, leave } = await waitingVersion();
  assert.deepEqual([phase(at), at.status.get().isOtherVersionRunning], ["idle", true]);
  const taken = at.ask({ text: "Go on", files: [file] });
  assert.equal(phase(at), "sending");
  chat.open("s2");
  await pass(16_000);
  assert.deepEqual(await taken, nothing);
  assert.deepEqual(chat.open("s2").status.get().returned, null);
  const back = chat.open("s1");
  assert.deepEqual(back.status.get().returned, { text: "Go on", files: [file], refused: null });
  back.tookReturned();
  assert.equal(back.status.get().returned, null);
  assert.deepEqual(started(), ["Why really?"]);
  leave();
});


test("a new wording is kept when the student goes away before it is sent", async () => {
  const { at, chat, leave, problems } = await waitingVersion();
  const key = keyOf(at, "Why?");
  const edited = at.editQuestion(key, "Why ever?");
  chat.open("s2");
  await pass(16_000);
  assert.equal(await edited, false);
  assert.deepEqual(problems, [{ code: "editNotSent", title: "Title of s1" }]);
  const back = chat.open("s1");
  assert.deepEqual(back.status.get().unsentEdit, { key, text: "Why ever?" });
  back.forgetEdit();
  assert.equal(back.status.get().unsentEdit, null);
  leave();
});


test("rewords a question, and shows the version that is asked for", async () => {
  const { at, leave } = await open();
  assert.equal(await at.editQuestion(keyOf(at, "Why?"), "Why really?"), true);
  await pass(200);
  refuse("conversation_changed");
  await pass(200);
  assert.equal(at.messages.get().at(-1)!.text, "Why really?");
  assert.equal(at.messages.get().at(-1)!.state, "unsent");
  leave();
  const { at: other } = await open("s3", { server: { updateBranchSelection: down } });
  assert.deepEqual([texts(other), other.messages.get()[0].versions?.previous],
    [["Why not?", "Hm."], 1]);
  other.showVersion(1);
  // The server only remembers the choice.
  await pass(0);
  assert.deepEqual(texts(other), ["Why?", "So."]);
});


test("a new wording that cannot go out is not taken because of what waited behind it", async () => {
  const { at, leave } = await waitingVersion();
  const edited = at.editQuestion(keyOf(at, "Why?"), "Why ever?");
  assert.equal(await at.editQuestion(keyOf(at, "Why?"), "Again"), false);
  assert.deepEqual(await at.ask({ text: "Then this" }), all);
  await pass(16_000);
  assert.equal(await edited, false);
  assert.deepEqual(at.status.get().waiting.map(({ text }) => text), ["Then this"]);
  leave();
});


test("sends an unsent question again, or drops it", async () => {
  const { at, leave } = await open();
  await at.ask({ text: "One" });
  await pass(200);
  refuse();
  const key = keyOf(at, "One");
  assert.equal(await at.sendUnsent(keyOf(at, "Why?")), false);
  assert.equal(await at.sendUnsent(key), true);
  assert.equal(at.discardUnsent(key), false);
  await pass(200);
  assert.deepEqual(started(), ["One", "One"]);
  refuse();
  assert.deepEqual([texts(at), at.messages.get().at(-1)!.state], [["Why?", "So.", "One"], "unsent"]);
  assert.equal(at.discardUnsent(key), true);
  assert.deepEqual(texts(at), ["Why?", "So."]);
  leave();
});


test("stops an answer, also one that is not on its way yet", async () => {
  const { at, leave, problems } = await open();
  await at.stop();
  await at.ask({ text: "One" });
  await at.stop();
  await pass(1_000);
  assert.deepEqual([started(), at.messages.get().at(-1)!.state], [[], "unsent"]);
  leave();
  const again = await open("s2");
  await again.at.ask({ text: "Two" });
  await pass(200);
  last().receive(1, "session", { session_id: "s2", turn_id: "t1" });
  const refused = again.at.stop();
  await pass(0);
  last().drop();
  Socket.reachable = false;
  await pass(120_000);
  await refused;
  assert.equal(again.problems.some(({ code }) => code === "unreachable"), true);
  assert.deepEqual(problems, []);
  again.leave();
});


test("a stop while files go up stops the question once it is there", async () => {
  let arrive = () => {};
  const { at, leave } = await open("s1", { server: {
    uploadInlineFiles: () => new Promise((resolve) => void (arrive = () => resolve([file]))),
  } });
  const taken = at.ask({ text: "Look", files: [{ type: "file", base64: "AA==" }] });
  const stopped = at.stop();
  await pass(0);
  assert.equal(phase(at), "sending");
  arrive();
  await pass(1_000);
  await stopped;
  assert.deepEqual([await taken, started(), at.messages.get().at(-1)!.state], [all, [], "unsent"]);
  leave();
});


test("stops only what is on screen", async () => {
  const { at, leave } = await waitingVersion();
  await at.stop();
  assert.deepEqual(commands("cancel_turn"), []);
  leave();
});


test("writes an answer again, and puts the old one back when the server refuses", async () => {
  const { at, leave, problems } = await open();
  assert.equal(at.status.get().canAnswerAgain, true);
  void at.answerAgain();
  await pass(200);
  assert.equal(commands("regenerate").length, 1);
  assert.deepEqual([phase(at), texts(at)], ["sending", ["Why?", ""]]);
  refuse("regenerate_busy");
  assert.deepEqual([phase(at), texts(at), problems], ["idle", ["Why?", "So."], [refusal]]);
  leave();
});


test("of two questions with the same key each is found by its own", async () => {
  const deleted: number[] = [];
  const metadata = { client_submission_id: "sub" };
  const { at, leave } = await open("s1", { server: { deleteMessage: async (_, id) => {
    deleted.push(id);
    return { detachedThreadIds: [], deletedMessageIds: [id] };
  } } }, { s1: detail("s1",
    [{ ...talk[0], metadata }, talk[1], { ...saved(3, "user", "Again", 2), metadata }]) });
  assert.equal(await at.deleteQuestion(keyOf(at, "Again")), true);
  assert.deepEqual(deleted, [3]);
  leave();
});


test("deletes a question, and says when the server did not", async () => {
  let isDown = true;
  const { at, leave, problems } = await open("s1", { server: { deleteMessage: async () => {
    if (isDown) throw new Error("down");
    return { detachedThreadIds: [], deletedMessageIds: [1, 2] };
  } } });
  assert.equal(await at.deleteQuestion(keyOf(at, "Why?")), false);
  assert.deepEqual([texts(at), problems], [["Why?", "So."], [{ code: "deleteFailed" }]]);
  isDown = false;
  assert.equal(await at.deleteQuestion(keyOf(at, "Why?")), true);
  assert.deepEqual(texts(at), []);
  leave();
});


test("renames, reads steps and changes settings, and stays as it was when that fails", async () => {
  const { at, leave } = await open("s1", {
    server: { updateSessionTitle: async (_, title) => {
      if (title === "Bad") throw new Error("down");
      return { title };
    } },
  });
  await assert.rejects(at.rename("Bad"));
  assert.equal(at.status.get().title, "Title of s1");
  await at.rename("Limits");
  assert.equal(at.status.get().title, "Limits");
  const model = { profile_id: "p", model_id: "m" };
  at.change({ books: ["Signals"], persona: "calm", model, webSearch: true });
  at.change({ persona: "" });
  assert.deepEqual(at.settings.get(), { books: ["Signals"], persona: "", model, webSearch: true });
  await at.ask({ text: "One" });
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([command.knowledge_bases, command.persona, command.llm_selection, command.tools],
    [["Signals"], "", model, ["reason", "web_search"]]);
  leave();
});


test("takes typed words as the answer to what the tutor asks, and leaves the files", async () => {
  const { at, leave } = await waiting();
  assert.deepEqual(await at.ask({ text: " ", files: [file] }), nothing);
  const taken = at.ask({ text: "The first", files: [file] });
  // The tutor's question takes one answer.
  assert.deepEqual(await at.ask({ text: "The second" }), nothing);
  await pass(0);
  assert.deepEqual(commands("submit_user_reply").map(({ text }) => text), ["The first"]);
  acknowledge("submit_user_reply");
  assert.deepEqual(await taken, { text: true, files: false });
  assert.deepEqual(started(), ["And then?"]);
  leave();
});


test("words for a question that is over become a message, with their files", async () => {
  const { at, leave, notices } = await waiting();
  done(3);
  await pass(0);
  assert.equal(phase(at), "waitingForStudent");
  const taken = at.ask({ text: "The first", files: [file] });
  await pass(0);
  acknowledge("submit_user_reply", false);
  await pass(500);
  assert.deepEqual(await taken, all);
  assert.deepEqual(notices.filter(({ code }) => code === "sentAsMessage"),
    [{ code: "sentAsMessage" }]);
  assert.deepEqual(started(), ["And then?", "The first"]);
  leave();
});

for (const [name, { arrive, row, isRunning, taken, sent, problem }] of Object.entries(outcomes)) {
  test(`a reply that is repeated after a lost connection, when the server ${name}`, async () => {
    const { at, leave, problems, rows } = await waiting();
    const answered = at.ask({ text: "The first", files: [file] });
    await pass(0);
    last().drop();
    await pass(1_000);
    const [reply, again] = commands("submit_user_reply");
    assert.equal(again.command_id, reply.command_id);
    if (row) {
      const answer = withEvent(saved(4, "assistant", "", 3), "tool_result", asksBack);
      const [asked] = answer.events!.map((event) => ({ ...event, turn_id: "t1" }));
      answer.events = [asked, ...row.map((metadata) =>
        ({ ...asked, type: "progress" as const, metadata }))];
      rows.s1 = detail("s1", [...talk, saved(3, "user", "And then?", 2), answer]);
    }
    if (isRunning) rows.s1 = { ...rows.s1, active_turns: [{ id: "t1" }] } as SessionDetail;
    arrive();
    acknowledge("submit_user_reply", false);
    await pass(500);
    assert.deepEqual(await answered, taken);
    if (sent.length) done(3);
    await pass(500);
    assert.deepEqual(started(), ["And then?", ...sent]);
    assert.deepEqual(problems, problem ? [{ code: problem }] : []);
    leave();
  });
}