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



test("an answer is only taken when it is the one the server has", async () => {
  const long = "\u{1F600}".repeat(200);
  const picked = [{ questionId: "q", text: "A" }];
  const cases: [string | typeof picked, Json, "accepted" | "alreadyAnswered"][] = [
    [picked, { reply_preview: "", answers: picked }, "accepted"],
    [picked, { reply_preview: "", answers: [{ questionId: "q", text: "B" }] }, "alreadyAnswered"],
    [picked, { reply_preview: "A" }, "alreadyAnswered"],
    // The server repeats the first 200 characters.
    [`${long}!`, { reply_preview: long }, "accepted"],
    ["A", { reply_preview: "", answers: picked }, "alreadyAnswered"],
  ];
  for (const [said, has, outcome] of cases) {
    Socket.all = [];
    const { at, leave, problems } = await waiting();
    const given = typeof said === "string"
      ? at.ask({ text: said }) : at.replyToTutor(card(at), said);
    await pass(0);
    last().receive(3, "progress", { ...resolved, ...has });
    acknowledge("submit_user_reply", false);
    await pass(500);
    const isTaken = outcome === "accepted";
    assert.deepEqual(await given,
      typeof said === "string" ? { text: isTaken, files: false } : outcome);
    assert.deepEqual(problems, isTaken ? [] : [{ code: outcome }]);
    leave();
  }
});


test("a long answer that was changed after its first 200 characters is another one", async () => {
  const long = "a".repeat(200);
  // One of 200 characters is repeated whole.
  for (const second of [`${long} one`, long, `${long} two`]) {
    Socket.all = [];
    const { at, leave, problems, rows } = await waiting();
    rows.s1 = { ...rows.s1, active_turns: [{ id: "t1" }] } as SessionDetail;
    const outcomes = [];
    for (const text of [`${long} one`, second]) {
      const taken = at.ask({ text });
      await pass(0);
      acknowledge("submit_user_reply", false);
      await pass(500);
      outcomes.push((await taken).text);
      rows.s1 = answeredWith({ ...resolved, reply_preview: long });
    }
    const isSame = !second.endsWith("two");
    assert.deepEqual(outcomes, [false, isSame]);
    assert.deepEqual(problems.map(({ code }) => code),
      ["replyUnconfirmed", ...(isSame ? [] : ["alreadyAnswered"])]);
    leave();
  }
});


test("a question with the id of an answered one waits for its own answer", async () => {
  const { at, leave, rows } = await waiting();
  rows.s1 = answeredWith(other);
  const late = at.ask({ text: "The first" });
  await pass(0);
  acknowledge("submit_user_reply", false);
  await pass(500);
  assert.deepEqual(await late, nothing);
  last().receive(3, "progress", other);
  asksTutor(4);
  const taken = at.ask({ text: "The second" });
  await pass(0);
  acknowledge("submit_user_reply");
  assert.deepEqual(await taken, { text: true, files: false });
  assert.deepEqual(commands("submit_user_reply").map(({ text }) => text),
    ["The first", "The second"]);
  leave();
});


test("the answer to a question of another turn does not count", () => {
  const [, , , { events = [] }] = answeredWith(resolved).messages!;
  const elsewhere = { ...events[1], turn_id: "t0", metadata: other };
  const rows = [{ events: [...events, elsewhere] }] as Parameters<typeof isAskUserAnswer>[1];
  assert.equal(isAskUserAnswer({ text: "The first" }, rows, "id:c", "t1"), true);
});


test("words that were too late for the question can go out as a message", async () => {
  const { at, leave, rows } = await waiting();
  rows.s1 = answeredWith(other);
  const taken = at.ask({ text: "The first" });
  await pass(0);
  acknowledge("submit_user_reply", false);
  await pass(500);
  assert.deepEqual(await taken, nothing);
  assert.deepEqual(await at.ask({ text: "The first" }), all);
  assert.equal(commands("submit_user_reply").length, 1);
  done(3);
  await pass(500);
  assert.deepEqual(started(), ["And then?", "The first"]);
  leave();
});


test("an answer for another turn is not taken for one to this question", async () => {
  const { at, leave, problems, rows } = await waiting();
  rows.s1 = { ...rows.s1, active_turns: [{ id: "t1" }] } as SessionDetail;
  const old = { ...card(at), turnId: "t0" };
  assert.equal(await at.replyToTutor(old, [{ questionId: "q", text: "A" }]), "gone");
  assert.deepEqual(problems, []);
  leave();
});


test("another account does not hear of an answer that came too late", async () => {
  let arrive = (_: SessionDetail) => {};
  let isSlow = false;
  const { at, leave, problems } = await open("s1", { server: { getSession: async () =>
    isSlow ? new Promise<SessionDetail>((resolve) => void (arrive = resolve))
      : detail("s1", talk) } });
  await at.ask({ text: "And then?" });
  await pass(200);
  named();
  asksTutor(2);
  isSlow = true;
  const taken = at.ask({ text: "The first" });
  await pass(0);
  acknowledge("submit_user_reply", false);
  await pass(0);
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "late" });
  arrive(answeredWith(other));
  await pass(500);
  assert.deepEqual([await taken, problems], [nothing, []]);
  leave();
});


test("the conversation is not read again when no answer could be sent", async () => {
  let reads = 0;
  const row = detail("s1", [talk[0], withEvent(talk[1], "tool_result", asksBack)]);
  const { at, leave } = await open("s1", { server: { getSession: async () => {
    reads += 1;
    return row;
  } } });
  const before = reads;
  assert.deepEqual(await at.ask({ text: "Go on" }), all);
  assert.equal(reads, before);
  leave();
});


test("a card and typed words do not both answer the tutor", async () => {
  const { at, leave } = await waiting();
  const answers = [{ questionId: "q", text: "A" }];
  const given = [at.replyToTutor(card(at), answers), at.replyToTutor(card(at), answers)];
  assert.deepEqual(await at.ask({ text: "B" }), nothing);
  assert.equal(await at.replyToTutor(card(at), [{ questionId: "q", text: "B" }]), "unconfirmed");
  await pass(0);
  assert.equal(new Set(commands("submit_user_reply").map(({ command_id }) => command_id)).size, 1);
  acknowledge("submit_user_reply");
  assert.deepEqual(await Promise.all(given), ["accepted", "accepted"]);
  leave();
});


test("files alone can be sent below a question that is long over", async () => {
  const { at, leave } = await open("s1", {},
    { s1: detail("s1", [talk[0], withEvent(talk[1], "tool_result", asksBack)]) });
  assert.deepEqual(await at.ask({ text: "", files: [file] }), all);
  await pass(200);
  assert.equal(commands("start_turn").length, 1);
  leave();
  Socket.all = [];
  const live = await waiting();
  done(3);
  assert.deepEqual(await live.at.ask({ text: "", files: [file] }), all);
  await pass(500);
  assert.equal(commands("start_turn").length, 2);
  live.leave();
});


test("words that nobody confirmed stay in the composer, or come back with the student", async () => {
  for (const goesAway of [false, true]) {
    Socket.all = [];
    const { at, chat, leave, problems } = await waiting();
    const taken = at.ask({ text: "The first" });
    await pass(0);
    if (goesAway) chat.open("s2");
    await pass(200_000);
    assert.deepEqual(await taken, nothing);
    assert.equal(problems.filter(({ code }) => code === "replyUnconfirmed").length, 1);
    assert.equal(chat.open("s1").status.get().returned?.text, goesAway ? "The first" : undefined);
    leave();
  }
});


test("answers the card of the tutor", async () => {
  const { at: first, chat, leave, problems } = await waiting();
  const old = chat.open("s2");
  await pass(0);
  const at = chat.open("s1");
  assert.equal(phase(first), "waitingForStudent");
  const question = card(at);
  assert.equal(question.state, "open");
  const answers = [{ questionId: "q", text: "A" }];
  assert.equal(await at.replyToTutor({ ...question, turnId: "t0" }, answers), "gone");
  const lost = at.replyToTutor(question, answers);
  await pass(200_000);
  assert.equal(await lost, "unconfirmed");
  // Its turn is the open one, but it is asked for from somewhere else.
  assert.equal(await old.replyToTutor({ ...question, turnId: undefined }, answers), "gone");
  assert.equal(problems.some(({ code }) => code === "replyUnconfirmed"), true);
  const taken = at.replyToTutor(question, answers);
  await pass(1_000);
  const command = commands("submit_user_reply").at(-1)!;
  assert.deepEqual([command.turn_id, command.answers], ["t1", answers]);
  acknowledge("submit_user_reply");
  assert.equal(await taken, "accepted");
  leave();
});