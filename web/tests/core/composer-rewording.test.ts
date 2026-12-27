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



test("messages that wait are in the box after a reload, oldest first, and are not sent", async () => {
  const { at, box } = await queued("Two");
  box.quote("A line.");
  box.addFiles([pdf()]);
  await prepared();
  await Upload.all[0].arrive("a");
  box.write("Three");
  await box.send();
  box.write("half");
  assert.deepEqual([waiting(at), text(box), items(box)], [["Two", "Three"], "half", []]);
  const other = page().chat.open("s1").composer;
  await pass(0);
  assert.equal(text(other), "half");
  const before = started().length;
  const after = reload().chat.open("s1");
  await pass(0);
  assert.equal(text(after.composer), "Two\n\nThree\n\nhalf");
  assert.deepEqual(items(after.composer), [["quote.md", "ready"], ["a.pdf", "ready"]]);
  assert.deepEqual([waiting(after), started().length], [[], before]);
  after.composer.write("");
  const again = reload().chat.open("s1").composer;
  await pass(0);
  assert.equal(text(again), "");
});


test("one that the tutor has read does not come back", async () => {
  const { at } = await queued("Two");
  read(at.status.get().waiting[0].id);
  await pass(100);
  assert.deepEqual(waiting(at), []);
  const after = reload().chat.open("s1");
  await pass(0);
  assert.equal(text(after.composer), "");
});


test("one that has gone out as its own question is on screen, and not in the box as well", async () => {
  const { at } = await queued("Two", "Three");
  finished();
  // Not a moment later.
  assert.deepEqual(waiting(at), ["Three"]);
  const after = reload().chat.open("s1");
  await pass(0);
  assert.equal(text(after.composer), "Three");
  assert.equal(unsent(after).at(-1), "Two");
});


test("taking one back puts its words, files and quotes in the box", async () => {
  const { at, box } = await queued("Two");
  box.write("Three");
  box.quote("A line.");
  box.addFiles([pdf("b.pdf", 7)]);
  await prepared();
  await Upload.all[0].arrive("b");
  await box.send();
  box.write("Four");
  await box.send();
  at.takeBack(at.status.get().waiting[2].id);
  assert.equal(text(box), "Four");
  box.write("half");
  at.takeBack(at.status.get().waiting[1].id);
  assert.deepEqual([waiting(at), text(box)], [["Two"], "Three\n\nhalf"]);
  assert.deepEqual(items(box), [["quote.md", "ready"], ["b.pdf", "ready"]]);
  assert.equal(box.state.get().items[1].bytes, 7);
  at.takeBack(at.status.get().waiting[0].id);
  assert.equal(text(box), "Two\n\nThree\n\nhalf");
  const after = reload().chat.open("s1").composer;
  await pass(0);
  assert.equal(text(after), "Two\n\nThree\n\nhalf");
});


test("one that waits in a conversation that was left can be taken back there, and survives a reload", async () => {
  const { chat } = await queued("Two");
  assert.equal(text(chat.open("s2").composer), "");
  const back = chat.open("s1");
  assert.deepEqual(waiting(back), ["Two"]);
  chat.open("s2");
  const after = reload().chat;
  const other = after.open("s2").composer;
  const own = after.open("s1").composer;
  await pass(0);
  assert.deepEqual([text(other), text(own)], ["", "Two"]);
});


test("messages behind a first question follow it to its id", async () => {
  const { first, socket } = await firstAsked();
  first.composer.write("Two");
  await first.composer.send();
  assert.deepEqual(waiting(first), ["Two"]);
  named("s2", socket);
  await pass(0);
  const after = reload().chat;
  const [fresh, own] = [after.start().composer, after.open("s2").composer];
  await pass(0);
  assert.deepEqual([text(fresh), text(own)], ["", "Two"]);
});


for (const isLeftFirst of [true, false]) {
  test(`messages behind a first question that was refused ${isLeftFirst ? "after" : "before"} the student left are in the next new one`, async () => {
    const { chat, first, socket } = await firstAsked();
    for (const words of ["Two", "Three"]) {
      first.composer.write(words);
      await first.composer.send();
    }
    first.composer.write("half");
    if (isLeftFirst) chat.open("s1");
    refuse("start_turn_rejected", {}, socket);
    await pass(200);
    // As long as it is open, they wait there.
    if (!isLeftFirst) {
      assert.deepEqual([waiting(first), text(first.composer)], [["Two", "Three"], "half"]);
      assert.equal(first.composer.reword(first.messages.get()[0].key), false);
    }
    const next = chat.start();
    await pass(200);
    assert.equal(text(next.composer), "Two\n\nThree\n\nhalf");
    assert.deepEqual([unsent(next), started()], [["Why?"], ["Why?"]]);
  });
}


test("those are not lost either while something else is written in the next new conversation", async () => {
  const { chat, first, socket } = await firstAsked();
  first.composer.write("Two");
  await first.composer.send();
  const second = chat.start().composer;
  second.write("Something else");
  refuse("start_turn_rejected", {}, socket);
  await pass(200);
  assert.equal(text(second), "Something else");
  const same = chat.start().composer;
  assert.equal(text(same), "Something else");
  same.write("");
  assert.equal(text(chat.start().composer), "Two");
});


test("another account does not get what waits, and it is there when the first one is back", async () => {
  const signIn = (user_id: string) =>
    updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id });
  signIn("x");
  const { chat } = await queued("Two");
  signIn("y");
  await pass(0);
  assert.equal(text(chat.open("s1").composer), "");
  signIn("x");
  assert.equal(text(chat.open("s1").composer), "Two");
});