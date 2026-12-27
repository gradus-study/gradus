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



test("one call sends the words and empties the box; pressing it twice asks once", async () => {
  const { at, box } = await open();
  assert.equal(await box.send(), false);
  box.write("Go on");
  assert.equal(box.state.get().canSend, true);
  const sent = [box.send(), box.send()];
  assert.equal(box.state.get().sending, "message");
  assert.deepEqual(await Promise.all(sent), [true, false]);
  await pass(200);
  assert.deepEqual([started(), text(box), box.state.get().sending], [["Go on"], "", null]);
  assert.ok(texts(at).includes("Go on"));
  // On screen, the browser keeps it as an unsent message; it does not come back in the box too.
  assert.equal(text(reload().chat.open("s1").composer), "");
});


test("a reload between the click and the screen puts everything back in the box", async () => {
  const { box } = await versionRunning();
  box.write("Go on");
  box.quote("A line.");
  void box.send();
  box.write("and this");
  await pass(0);
  const { sending, canSend } = box.state.get();
  assert.deepEqual([sending, canSend], ["message", false]);
  // Another tab does not take it for its own.
  const other = page().chat.open("s1").composer;
  await pass(10 * 60_000);
  assert.equal(text(other), "and this");
  const { composer } = reload().chat.open("s1");
  await pass(0);
  assert.deepEqual([text(composer), items(composer)],
    ["Go on\n\nand this", [["quote.md", "ready"]]]);
  assert.deepEqual(started(), ["Why really?"]);
  // Once only.
  composer.write("");
  assert.equal(text(reload().chat.open("s1").composer), "");
});


test("a tab that was closed on the way loses nothing either: one that is open has it at once", async () => {
  const { box, leave } = await versionRunning();
  const other = page().chat.open("s1").composer;
  box.write("Go on");
  void box.send();
  await pass(0);
  const next = page().chat.open("s1").composer;
  await pass(0);
  assert.deepEqual([text(other), text(next)], ["", ""]);
  leave();
  await pass(0);
  assert.equal(text(next), "Go on");
  assert.equal(text(page().chat.open("s1").composer), "Go on");
});


test("a browser without locks has it twice rather than not at all", async () => {
  locks.remove();
  const { box } = await versionRunning();
  box.write("Go on");
  void box.send();
  await pass(0);
  assert.equal(text(page().chat.open("s1").composer), "Go on");
});


test("what was not sent is in the box of its own conversation, also when the student left", async () => {
  const { box, chat } = await versionRunning();
  box.write("Go on");
  const sent = box.send();
  const other = chat.open("s2");
  other.composer.write("there");
  await pass(16_000);
  assert.equal(await sent, false);
  assert.equal(text(other.composer), "there");
  assert.equal(text(chat.open("s1").composer), "Go on");
  assert.equal(text(reload().chat.open("s1").composer), "Go on");
});


test("files that the server refuses are named, and the rest is in the box again", async () => {
  const { box, problems } = await open();
  box.addFiles([pdf("a.pdf", 7), pdf("b.pdf", 8)]);
  await prepared();
  await Upload.all[0].arrive("a");
  await Upload.all[1].arrive("b");
  box.write("Look");
  assert.equal(await box.send(), true);
  await pass(200);
  assert.deepEqual(items(box), []);
  box.write("later words");
  refuse("attachment_unavailable", { attachments: [{ upload_id: "a" }] });
  await pass(0);
  assert.equal(text(box), "Look\n\nlater words");
  assert.deepEqual(items(box), [["b.pdf", "ready"], ["a.pdf", "missing"]]);
  assert.equal(box.state.get().items[0].bytes, 8);
  assert.deepEqual(problems, [{ code: "filesRefused", missing: ["a.pdf"] }]);
  // It says so until the student has taken it away.
  assert.equal(box.state.get().canSend, false);
  box.remove(box.state.get().items[1].id);
  assert.equal(box.state.get().canSend, true);
  assert.deepEqual(Upload.deleted, []);
});


test("a first question on its way does not show as unsent in a second new conversation", async () => {
  const { chat, socket } = await firstAsked();
  const second = chat.start();
  assert.deepEqual([texts(second), text(second.composer)], [[], ""]);
  named("s2", socket);
  await pass(0);
  assert.deepEqual([texts(second), texts(chat.start())], [[], []]);
});


for (const hasAsked of [false, true]) {
  test(`a first question refused then is offered in ${hasAsked ? "the next" : "that"} new one`, async () => {
    const { chat, problems, socket } = await firstAsked();
    const second = chat.start();
    second.composer.write("Something else");
    if (hasAsked) {
      await second.composer.send();
      await pass(200);
    }
    refuse("start_turn_rejected", {}, socket);
    await pass(200);
    assert.deepEqual(problems, [{ code: "refused", message: "Not now." }]);
    // Never in the box, among other words; and nothing gets between a question and its answer.
    assert.equal(text(second.composer), hasAsked ? "" : "Something else");
    assert.deepEqual(unsent(second), hasAsked ? [] : ["Why?"]);
    if (hasAsked) assert.deepEqual(unsent(chat.start()), ["Why?"]);
  });
}


test("words in a second new conversation stay there although the first box was never looked at", async () => {
  const { chat } = page();
  const first = chat.start();
  await first.ask({ text: "Why?" });
  await pass(200);
  const socket = last();
  const second = chat.start();
  second.composer.write("Something else");
  assert.equal(text(first.composer), "");
  named("s2", socket);
  await pass(0);
  assert.equal(text(second.composer), "Something else");
  assert.equal(text(chat.open("s2").composer), "");
});


test("words written under a first question follow it, also when that has been left", async () => {
  const { chat, first, socket } = await firstAsked();
  first.composer.write("And then?");
  const second = chat.start();
  assert.equal(text(second.composer), "");
  second.composer.write("Something else");
  named("s2", socket);
  await pass(0);
  assert.deepEqual([text(second.composer), text(chat.open("s2").composer)],
    ["Something else", "And then?"]);
  const after = reload().chat;
  assert.deepEqual([text(after.start().composer), text(after.open("s2").composer)],
    ["Something else", "And then?"]);
});


test("without that question they are in the next new conversation with an empty box", async () => {
  const { chat, first, socket } = await firstAsked();
  first.composer.write("And then?");
  const second = chat.start();
  second.composer.write("Something else");
  refuse("start_turn_rejected", {}, socket);
  await pass(0);
  assert.equal(text(second.composer), "Something else");
  second.composer.write("");
  assert.equal(text(chat.start().composer), "And then?");
});


test("words under a question that was refused at once are in the next new conversation too", async () => {
  const { chat, first } = await firstAsked();
  first.composer.write("And then?");
  refuse("start_turn_rejected");
  await pass(0);
  assert.equal(text(chat.start().composer), "And then?");
});


test("a first question that never got on screen is in the next new conversation", async () => {
  const { chat } = page();
  const first = chat.start({ mode: "learning" });
  first.composer.write("Why?");
  void first.switchLearningMode("review");
  const sent = first.composer.send();
  const second = chat.start().composer;
  assert.equal(text(second), "");
  await pass(200);
  assert.deepEqual([await sent, text(second), started()], [false, "Why?", []]);
});


test("a reload finds them as well before the first question has an outcome", async () => {
  const { chat, first } = await firstAsked();
  first.composer.write("And then?");
  chat.start().composer.write("Something else");
  const after = reload().chat.start().composer;
  await pass(0);
  assert.equal(text(after), "And then?\n\nSomething else");
});


test("words written while a new conversation gets its id stay, and so does the box", async () => {
  const { first } = await firstAsked();
  const { composer: box } = first;
  box.write("And then?");
  named("s2");
  await pass(0);
  assert.deepEqual([first.composer === box, text(box)], [true, "And then?"]);
  const after = reload().chat;
  assert.equal(text(after.open("s2").composer), "And then?");
  assert.equal(text(after.start().composer), "");
});


test("sending waits for the files, and stops waiting when something else comes first", async () => {
  const { at, box, chat } = await open();
  box.write("Look");
  box.addFiles([pdf()]);
  await prepared();
  const sent = box.send();
  await pass(0);
  assert.deepEqual([box.state.get().sending, started()], ["files", []]);
  await Upload.all[0].arrive("a");
  assert.equal(await sent, true);
  await pass(200);
  assert.deepEqual(commands("start_turn")[0].attachments, [{ type: "upload", upload_id: "a" }]);
  assert.equal(phase(at), "sending");

  for (const stop of [
    (next: Composer) => next.cancelSend(),
    (next: Composer) => next.write("Next one"),
    () => chat.open("s1"),
    () => Upload.all.at(-1)!.fail(),
  ]) {
    const next = chat.open("s2").composer;
    next.write("Next");
    next.addFiles([pdf()]);
    await prepared();
    const waiting = next.send();
    await stop(next);
    assert.equal(await waiting, false);
    const { sending, text: words, items: files } = chat.open("s2").composer.state.get();
    assert.deepEqual([sending, words.slice(0, 4), files.length], [null, "Next", 1]);
    chat.open("s2").composer.remove(files[0].id);
  }
  assert.equal(started().length, 1);
});