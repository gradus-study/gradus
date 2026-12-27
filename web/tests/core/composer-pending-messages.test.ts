// MIT-licensed project file (not derived from DeepTutor sources).
// Writing a message and sending it with one call. First where words or files could get lost.
import assert from "node:assert/strict";

import { afterEach, beforeEach, test } from "node:test";


import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";

import type { Composer } from "../../core/composer/composer";

import { commands, detail, page as openPage, phase, talk, texts } from "./chat-page";

import { last, pass, Socket, standInBrowser, standInLocks, type Json } from "./stand-ins";
import * as support from "../helpers/composer-support";
import { leaves, locks } from "../helpers/composer-support";
const Upload = support.Upload;
const leaveAll = support.leaveAll;
const page = support.page;
const reload = support.reload;
const open = support.open;
const prepared = support.prepared;
const text = support.text;
const items = support.items;
const pdf = support.pdf;
const started = support.started;
const named = support.named;
const refuse = support.refuse;
const asksBack = support.asksBack;
const versionRunning = support.versionRunning;
const firstAsked = support.firstAsked;
const unsent = support.unsent;
const queued = support.queued;
const waiting = support.waiting;
const finished = support.finished;
const read = support.read;
const picture = support.picture;
const quoted = support.quoted;
const rewordable = support.rewordable;
const tell = support.tell;
const asked = support.asked;
const realRequest = support.realRequest;
const realFetch = support.realFetch;
const why = support.why;
const so = support.so;



test("a question of the tutor that comes while files are on their way does not get them", async () => {
  const { at, box } = await open();
  await at.ask({ text: "One" });
  await pass(200);
  named();
  box.write("Look");
  box.addFiles([pdf()]);
  await prepared();
  const sent = box.send();
  last().receive(2, "tool_result", asksBack);
  await pass(100);
  assert.equal(phase(at), "waitingForStudent");
  assert.equal(await sent, false);
  assert.equal(text(box), "Look");
  // Now it is meant for the question, which takes the words only.
  await Upload.all[0].arrive("a");
  const answered = box.send();
  await pass(200);
  last().receive(0, "command_ack", {}, "", { command_type: "submit_user_reply",
    command_id: commands("submit_user_reply")[0].command_id, accepted: true });
  assert.equal(await answered, true);
  assert.deepEqual([text(box), items(box), box.state.get().canSend], ["", [["a.pdf", "ready"]], false]);
});


test("an answer to the tutor does not wait for files, which it does not take", async () => {
  const { at, box } = await open();
  await at.ask({ text: "One" });
  await pass(200);
  named();
  last().receive(2, "tool_result", asksBack);
  await pass(100);
  box.addFiles([pdf()]);
  await prepared();
  box.write("The first");
  const answered = box.send();
  await pass(200);
  assert.deepEqual([commands("submit_user_reply").length, items(box)], [1, [["a.pdf", "uploading"]]]);
  last().receive(0, "command_ack", {}, "", { command_type: "submit_user_reply",
    command_id: commands("submit_user_reply")[0].command_id, accepted: true });
  assert.equal(await answered, true);
  await Upload.all[0].arrive("a");
  assert.deepEqual([text(box), items(box)], ["", [["a.pdf", "ready"]]]);
});


test("a file that cannot be added says why until it is taken away", async () => {
  const { box, chat } = await open();
  box.addFiles([pdf("empty.pdf", 0), pdf("big.pdf", 300 * 1024 * 1024), new File(["x"], "a.exe"), pdf("ok.pdf")]);
  assert.deepEqual(items(box).map(([, state]) => state), Array(4).fill("preparing"));
  await prepared();
  assert.deepEqual(items(box), [
    ["empty.pdf", "empty"], ["big.pdf", "too_large"], ["a.exe", "unsupported"], ["ok.pdf", "uploading"],
  ]);
  assert.deepEqual(box.state.get().items[1].state,
    { is: "failed", code: "too_large", limit: 200 * 1024 * 1024, canRetry: false });
  box.write("Look");
  assert.deepEqual([box.state.get().canSend, await box.send()], [false, false]);
  chat.open("s2");
  assert.equal(chat.open("s1").composer.state.get().items.length, 4);
});


test("all files of a message together have a limit too", async () => {
  const { box } = await open();
  const size = 150 * 1024 * 1024;
  box.addFiles([pdf("a.pdf", size)]);
  await prepared();
  box.addFiles([pdf("b.pdf", size)]);
  await prepared();
  assert.deepEqual(items(box), [["a.pdf", "uploading"], ["b.pdf", "message_too_large"]]);
});


test("a file that is prepared after the student has left is in its own conversation", async () => {
  const { box, chat } = await open();
  box.addFiles([pdf()]);
  const other = chat.open("s2").composer;
  await prepared();
  const { composer } = chat.open("s1");
  assert.deepEqual([items(other), items(composer)], [[], [["a.pdf", "uploading"]]]);
  // One taken away meanwhile is not uploaded.
  composer.addFiles([pdf("b.pdf")]);
  composer.remove(composer.state.get().items[1].id);
  await prepared();
  assert.deepEqual([items(composer).length, Upload.all.length], [1, 1]);
});


test("an upload that broke off can be tried again; one of the page before cannot", async () => {
  const { box } = await open();
  box.addFiles([pdf()]);
  await prepared();
  const [{ id }] = box.state.get().items;
  await Upload.all[0].fail();
  assert.deepEqual(box.state.get().items[0].state,
    { is: "failed", code: "interrupted", canRetry: true });
  box.retry(id);
  await pass(0);
  assert.deepEqual(items(box), [["a.pdf", "uploading"]]);
  await Upload.all[1].arrive("a");
  assert.deepEqual([items(box), box.state.get().items[0].id], [[["a.pdf", "ready"]], id]);
});


test("a file that the server has let go is marked at that moment", async () => {
  const { box } = await open();
  box.addFiles([pdf()]);
  await prepared();
  await Upload.all[0].arrive("a", 1_060);
  assert.deepEqual(items(box), [["a.pdf", "ready"]]);
  let isTold = false;
  box.state.subscribe(() => void (isTold = true));
  await pass(61_000);
  assert.deepEqual([isTold, items(box)], [true, [["a.pdf", "expired"]]]);
});


test("taking a file away frees it on the server", async () => {
  const { box } = await open();
  box.addFiles([pdf("a.pdf"), pdf("b.pdf")]);
  await prepared();
  await Upload.all[0].arrive("a");
  await Upload.all[1].arrive("b");
  box.remove(box.state.get().items[0].id);
  assert.deepEqual([Upload.deleted, items(box)], [["a"], [["b.pdf", "ready"]]]);
});


test("the same passage is quoted once", async () => {
  const { box } = await open();
  for (const passage of ["A line.", "A line. ", "Another."]) box.quote(passage);
  const { items: quotes } = box.state.get();
  assert.deepEqual(quotes.map(({ kind }) => kind), ["quote", "quote"]);
  assert.equal(new Set(quotes.map(({ id }) => id)).size, 2);
});


test("a wording that comes back still takes the place of its question", async () => {
  const { at, box } = await open();
  const { key } = at.messages.get()[0];
  await at.editQuestion(key, "Why really?");
  await pass(200);
  refuse("attachment_unavailable");
  await pass(0);
  assert.deepEqual([text(box), box.state.get().rewording, at.status.get().returned],
    ["Why really?", key, null]);
  await box.send();
  await pass(200);
  assert.deepEqual(commands("start_turn").map(({ edited_message_id: id }) => id), [1, 1]);
});


test("another account finds an empty box, and the old one does nothing", async () => {
  const signIn = (user_id: string) =>
    updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id });
  signIn("x");
  const { box, chat } = await open();
  box.write("private");
  signIn("y");
  await pass(0);
  assert.equal(text(box), "");
  box.write("late");
  assert.deepEqual([box.state.get().canSend, await box.send()], [false, false]);
  assert.equal(text(chat.open("s1").composer), "");
  signIn("x");
  assert.equal(text(chat.open("s1").composer), "private");
});