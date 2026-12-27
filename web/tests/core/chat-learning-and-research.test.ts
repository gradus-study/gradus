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



test("answers and skips practice, one turn at a time", async () => {
  const group = { question_id: "g", prompt: "Two of them", question_type: "group", questions: [
    { question_id: "a", prompt: "1 + 1?" }, { question_id: "b", prompt: "2 + 2?" },
  ] };
  const { at, leave, problems } = await open("s1", {}, { s1: detail("s1", [
    talk[0], withEvent(talk[1], "tool_result", { tool_metadata: { mastery_question: group } }),
  ], learning()) });
  assert.equal(await at.answerPractice("q", " "), false);
  assert.equal(await at.answerPractice("g", [{ questionId: "b", text: "4" }]), true);
  assert.equal(await at.skipPractice("g", "Skip it"), false);
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([command.content, command.mastery_answer, command.tools, command.capability],
    ["2. 4", { question_id: "g", text: "2. 4", answers: { b: "4" } }, null, "tm_mastery"]);
  refuse();
  assert.deepEqual([problems, phase(at)], [[refusal], "idle"]);
  leave();
});


test("skips a practice question in the student's words", async () => {
  const { at, leave } = await open("s1", {}, { s1: detail("s1", talk, learning()) });
  assert.equal(await at.skipPractice("q", "Skip it"), true);
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([command.content, command.mastery_skip], ["Skip it", { question_id: "q" }]);
  leave();
});


test("changes the learning mode with the newest course path, once the server agrees", async () => {
  const asked: string[][] = [];
  let failure: Error | null = null;
  const { at, leave, problems, rows } = await open("s1", { turnSettings: {
    changeLearningMode: async (...request) => {
      asked.push(request);
      if (failure) throw failure;
      return request[2];
    },
  } }, { s1: detail("s1", talk, learning()) });
  rows.s1 = detail("s1", talk, learning({ mastery_path_id: "moved" }));
  const now = () => at.status.get().learning;
  failure = new ApiError(
    { code: "http", message: "No outline yet.", retryable: false, scope: "network", status: 409 });
  assert.equal(await at.switchLearningMode("review"), false);
  for (failure of [new TypeError("down"), new ApiError(
    { code: "http", message: "Broken.", retryable: true, scope: "network", status: 503 })]) {
    assert.equal(await at.switchLearningMode("review"), false);
  }
  assert.deepEqual(problems, [{ code: "refused", message: "No outline yet." },
    ...Array(2).fill({ code: "learningModeNotChanged" })]);
  assert.deepEqual(now(), { mode: "study", pathId: "p" });
  failure = null;
  assert.equal(await at.switchLearningMode("review"), true);
  assert.deepEqual([asked.at(-1), now()],
    [["moved", "s1", "review"], { mode: "review", pathId: "moved" }]);
  await at.ask({ text: "One" });
  assert.equal(await at.switchLearningMode("study"), false);
  assert.equal(asked.length, 4);
  leave();
});


test("changes the learning mode only here while there is no course path", async () => {
  const { at, chat, leave } = await open();
  assert.equal(await at.switchLearningMode("study"), false);
  const fresh = chat.start({ mode: "learning", begin: "outline" });
  assert.equal(await fresh.switchLearningMode("study"), true);
  await fresh.ask({ text: "One" });
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([command.capability, command.mastery_session_mode], ["tm_mastery", "study"]);
  leave();
});


test("a question asked while the learning mode changes goes to the new one", async () => {
  let agree = (_: "review") => {};
  const { at, chat, leave } = await open("s1", { turnSettings: {
    changeLearningMode: () => new Promise((resolve) => void (agree = resolve)),
  } }, { s1: detail("s1", talk, learning()) });
  const changed = at.switchLearningMode("review");
  const taken = [at.ask({ text: "One" }), at.ask({ text: "Two" })];
  await pass(0);
  assert.deepEqual([phase(at), started()], ["sending", []]);
  agree("review");
  assert.deepEqual([await changed, ...await Promise.all(taken)], [true, all, all]);
  await pass(200);
  assert.deepEqual(started(), ["One"]);
  assert.equal(commands("start_turn")[0].mastery_session_mode, "review");
  at.takeBack(at.status.get().waiting[0].id);
  done(1);
  // What the server has agreed to also counts for a student who is gone.
  const again = at.switchLearningMode("study");
  await pass(0);
  chat.open("s2");
  agree("review");
  await pass(0);
  assert.equal(await again, true);
  leave();
});


test("begins a research from its outline, as it was asked for", async () => {
  const { at, leave, problems } = await open("s1", {}, outline());
  const [question, { key }] = at.messages.get();
  assert.equal(await at.startResearch(question.key, poles), false);
  assert.equal(await at.startResearch(key, [{ title: " ", overview: "" }]), false);
  assert.equal(await at.startResearch(key, poles), true);
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([
    command.content, command.capability, command.config, command.persist_user_message, command.tools,
    command.knowledge_bases, command.persona, command.history_references,
    (command.attachments as Json[]).map(({ id }) => id),
  ], [
    "Filters", "deep_research",
    { depth: "deep", confirmed_outline: [{ title: "Zeros", overview: "Where" }] }, false,
    ["paper_search"], ["Signals"], "calm", ["s7"], ["f1"],
  ]);
  assert.equal(at.messages.get().length, 2);
  assert.equal(await at.startResearch(key, poles), false);
  refuse();
  const state = () => at.messages.get()[1].parts.flatMap(
    (part) => part.kind === "research" ? [part.state] : []);
  assert.deepEqual(problems, [refusal]);
  assert.notDeepEqual(state(), ["researching"]);
  assert.equal(await at.startResearch(key, poles), true);
  await pass(200);
  named();
  last().receive(2, "result", {
    response: "# Filters\n\n## 1. A\n\na\n\n## 2. B\n\nb\n\n## 3. C\n\nc.",
  });
  done(3, 2);
  assert.deepEqual([state(), phase(at)], [["done"], "idle"]);
  assert.equal(await at.startResearch(key, poles), false);
  leave();
});


test("reads all the steps behind an answer, and goes back to the few", async () => {
  const step = (seq: number) => ({ type: "thinking", source: "chat", stage: "thinking", content: `${seq}`,
    seq, timestamp: 1, session_id: "s1", turn_id: "t0", metadata: { call_id: `${seq}` } });
  const { at, leave } = await open("s1", { server: { getMessageTrace: async () => ({
    events: [step(1), step(2)], session_id: "s1", message_id: 2, turn_id: "t0", total: 2,
    last_seq: 2, next_seq: null, complete: true,
  }) as MessageTracePage } }, { s1: detail("s1", [talk[0], {
    ...talk[1], events: [step(1)], trace: { turn_id: "t0", truncated: true, total: 2 },
  } as unknown as SessionMessage]) });
  const count = () => at.messages.get()[1].parts
    .flatMap((part) => part.kind === "steps" ? part.events : []).length;
  const { key } = at.messages.get()[1];
  assert.equal(count(), 1);
  await at.showSteps(key);
  assert.equal(count(), 2);
  at.hideSteps(key);
  assert.ok(count() < 2);
  leave();
});


test("a plain question below an old research goes to the tutor", async () => {
  const rows = outline();
  rows.s1.preferences = { capability: "deep_research" };
  const { at, leave } = await open("s1", {}, rows);
  await at.ask({ text: "And poles?" });
  await pass(200);
  assert.equal(commands("start_turn")[0].capability, null);
  leave();
});