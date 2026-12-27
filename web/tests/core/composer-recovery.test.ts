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



test("rewording a question brings its files into the box; what was there waits and returns", async () => {
  const { box, key } = await rewordable();
  assert.equal(box.reword(key), true);
  assert.deepEqual([box.state.get().rewording, text(box), items(box)],
    [key, "Why?", [["a.png", "ready"], ["quote.md", "ready"]]]);
  // The upload that waits goes on.
  await Upload.all[0].arrive("a");
  box.write("Why really?");
  assert.equal(await box.send(), true);
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([command.content, command.edited_message_id, command.parent_message_id],
    ["Why really?", 1, null]);
  assert.equal((command.attachments as Json[]).length, 2);
  assert.deepEqual([box.state.get().rewording, text(box), items(box)], [null, "half", [["a.pdf", "ready"]]]);
});


test("a wording that is dropped leaves the box as it was, and frees only its own new files", async () => {
  const { box, key } = await rewordable();
  box.reword(key);
  box.write("Why really?");
  box.addFiles([pdf("new.pdf")]);
  await prepared();
  await Upload.all[1].arrive("n");
  box.stopRewording();
  assert.deepEqual([box.state.get().rewording, text(box), items(box)], [null, "half", [["a.pdf", "uploading"]]]);
  assert.deepEqual(Upload.deleted, ["n"]);
  box.stopRewording();
  assert.equal(text(box), "half");
});


test("a reload while a question is reworded keeps both texts", async () => {
  const { box, key } = await rewordable();
  box.reword(key);
  await Upload.all[0].arrive("a");
  box.write("Why really?");
  const { composer } = reload().chat.open("s1");
  // Its question is not there yet.
  assert.deepEqual([composer.state.get().rewording !== null, composer.state.get().canSend], [true, false]);
  await pass(0);
  assert.deepEqual([composer.state.get().rewording, composer.state.get().canSend, text(composer)],
    [key, true, "Why really?"]);
  assert.equal(items(composer).length, 2);
  // Emptied, it is still that wording.
  composer.write("");
  items(composer).forEach(() => composer.remove(composer.state.get().items[0].id));
  const again = reload().chat.open("s1").composer;
  await pass(0);
  assert.deepEqual([again.state.get().rewording, text(again)], [key, ""]);
  again.stopRewording();
  assert.deepEqual([text(again), items(again)], ["half", [["a.pdf", "ready"]]]);
});


test("a file that is being prepared when its text is put aside is not lost", async () => {
  const { at, box } = await open();
  box.addFiles([pdf()]);
  box.reword(at.messages.get()[0].key);
  await prepared();
  await Upload.all[0].arrive("a");
  box.stopRewording();
  assert.deepEqual(items(box), [["a.pdf", "ready"]]);
});


test("a wording that the server refuses takes the place of its question the next time, also after a reload", async () => {
  const { box, key } = await rewordable();
  await Upload.all[0].arrive("a");
  box.reword(key);
  box.write("Why really?");
  await box.send();
  await pass(200);
  box.write("half and more");
  refuse("attachment_unavailable");
  await pass(0);
  assert.deepEqual([box.state.get().rewording, text(box)], [key, "Why really?"]);
  const { composer } = reload().chat.open("s1");
  await pass(0);
  assert.deepEqual([composer.state.get().rewording, text(composer)], [key, "Why really?"]);
  await composer.send();
  await pass(200);
  assert.deepEqual(commands("start_turn").map(({ edited_message_id: id }) => id), [1, 1]);
  assert.equal(text(composer), "half and more");
});


test("a reload while a wording is on its way brings it back as a wording", async () => {
  const { at, box } = await versionRunning();
  const { key } = at.messages.get()[0];
  box.write("half");
  box.reword(key);
  box.write("Why, then?");
  void box.send();
  await pass(0);
  assert.deepEqual([box.state.get().sending, text(box)], ["message", "half"]);
  assert.equal(box.reword(key), false);
  const { composer } = reload().chat.open("s1");
  await pass(0);
  assert.deepEqual([text(composer), composer.state.get().rewording], ["Why, then?", key]);
  composer.stopRewording();
  assert.equal(text(composer), "half");
});


test("a wording waits for the answer that is being written, and never answers the tutor", async () => {
  const { at, box } = await queued("Two");
  const [{ key }] = at.messages.get();
  assert.equal(box.reword(key), true);
  box.write("Why really?");
  assert.deepEqual([box.state.get().canSend, await box.send()], [false, false]);
  last().receive(2, "tool_result", asksBack);
  await pass(100);
  assert.deepEqual([phase(at), box.state.get().canSend, await box.send()], ["waitingForStudent", false, false]);
  // A message that is taken back meanwhile is no part of the wording.
  at.takeBack(at.status.get().waiting[0].id);
  assert.equal(text(box), "Why really?");
  box.stopRewording();
  assert.equal(text(box), "Two");
});


test("one question at a time is reworded, and only a saved one", async () => {
  const { at, box } = await open("s3");
  const [{ key }] = at.messages.get();
  assert.equal(box.reword("question:99"), false);
  assert.equal(box.reword(at.messages.get()[1].key), false);
  assert.equal(box.reword(key), true);
  box.write("changed");
  assert.equal(box.reword(key), true);
  assert.equal(text(box), "changed");
  // With another version on screen it cannot go out.
  at.showVersion(1);
  assert.deepEqual([box.state.get().canSend, box.reword(at.messages.get()[0].key)], [false, false]);
  assert.deepEqual([text(box), box.state.get().rewording], ["changed", key]);
  at.showVersion(3);
  assert.equal(box.state.get().canSend, true);
});


test("a wording that waits for its file does not go out once it is dropped or out of sight", async () => {
  const { at, box } = await open("s3");
  const [{ key }] = at.messages.get();
  box.write("half");
  for (const change of [() => box.stopRewording(), () => at.showVersion(1)]) {
    box.reword(key);
    box.write("changed");
    box.addFiles([pdf()]);
    await prepared();
    const sent = box.send();
    assert.equal(box.state.get().sending, "files");
    change();
    await Upload.all.at(-1)!.arrive("a");
    assert.deepEqual([await sent, started()], [false, []]);
  }
  assert.deepEqual([text(box), box.state.get().rewording], ["changed", key]);
});


for (const isNamed of [false, true]) {
  test(`what a closed tab had for a new conversation is not put into one that ${isNamed ? "has its id" : "has begun"}`, async () => {
    const other = await firstAsked();
    other.first.composer.write("From there");
    await other.first.composer.send();
    const { chat, first: mine, socket } = await firstAsked();
    if (isNamed) named("s2", socket);
    other.leave();
    await pass(0);
    assert.equal(text(mine.composer), "");
    if (!isNamed) named("s2", socket);
    await pass(0);
    assert.equal(text(mine.composer), "");
    const next = chat.start().composer;
    await pass(0);
    assert.equal(text(next), "From there");
  });
}


test("the wording of a question that was deleted becomes ordinary words", async () => {
  const { at, box } = await open("s3");
  const [{ key }] = at.messages.get();
  box.write("half");
  box.reword(key);
  box.write("changed");
  assert.equal(await at.deleteQuestion(key), true);
  await pass(0);
  assert.deepEqual([box.state.get().rewording, text(box)], [null, "changed\n\nhalf"]);
});


for (const isDeleted of [false, true]) {
  test(`a tab that does not have the reworded question yet leaves the wording alone${isDeleted ? ", until the server says that it is gone" : ""}`, async () => {
    const other = await open();
    const { at, box, rows } = await open("s1", { s1: detail("s1", [why, so, asked]) });
    const { key } = at.messages.get().at(-1)!;
    box.write("half");
    box.reword(key);
    box.write("And what then?");
    tell();
    other.at.change({ webSearch: true });
    await pass(0);
    const { rewording, canSend } = other.box.state.get();
    assert.deepEqual([rewording, canSend, text(other.box)], [key, false, "And what then?"]);
    tell();
    assert.deepEqual([box.state.get().rewording, text(box)], [key, "And what then?"]);
    // Reading it again tells whether the question is there.
    if (!isDeleted) other.rows.s1 = rows.s1;
    other.chat.open("s2");
    const again = other.chat.open("s1").composer;
    await pass(0);
    assert.deepEqual([again.state.get().rewording, text(again)],
      isDeleted ? [null, "And what then?\n\nhalf"] : [key, "And what then?"]);
    if (isDeleted) return;
    assert.equal(again.state.get().canSend, true);
    await box.send();
    await pass(200);
    assert.deepEqual(commands("start_turn").map(({ edited_message_id: id }) => id), [3]);
  });
}


test("a wording that comes while the conversation is being read waits for the next reading", async () => {
  let answer = (_rows: ReturnType<typeof detail>) => {};
  const slow = page({ server: { getSession: () => new Promise((resolve) => {
    answer = resolve;
  }) } }).chat.open("s1");
  await pass(0);
  const { at, box } = await open("s1", { s1: detail("s1", [why, so, asked]) });
  assert.equal(phase(slow), "loading");
  const { key } = at.messages.get().at(-1)!;
  box.reword(key);
  tell();
  // What the server had before.
  answer(detail("s1", talk));
  await pass(0);
  assert.deepEqual([phase(slow), slow.composer.state.get().rewording, box.state.get().rewording],
    ["idle", key, key]);
});


for (const event of ["pageshow", "visibilitychange"]) {
  test(`a page that lost its lock while it was put aside takes it again (${event})`, async () => {
    const { leave } = await queued("Two");
    locks.suspend();
    window.dispatchEvent(new Event(event));
    const next = page().chat.open("s1").composer;
    await pass(0);
    assert.equal(text(next), "");
    // Also the second time, and it waits behind itself when it had not lost it.
    window.dispatchEvent(new Event(event));
    locks.suspend();
    window.dispatchEvent(new Event(event));
    window.dispatchEvent(new Event(event));
    await pass(0);
    assert.equal(text(page().chat.open("s1").composer), "");
    await pass(0);
    assert.equal(text(next), "");
    leave();
    await pass(0);
    assert.equal(text(next), "Two");
  });
}


test("a page that lost its place in the line waits again, once by itself and then when it is shown", async () => {
  const { leave } = await queued("Two");
  const next = page().chat.open("s1").composer;
  await pass(0);
  locks.refuseWaiting();
  await pass(0);
  locks.refuseWaiting();
  await pass(0);
  window.dispatchEvent(new Event("pageshow"));
  await pass(0);
  assert.equal(text(next), "");
  leave();
  await pass(0);
  assert.equal(text(next), "Two");
});


test("and by itself it is enough after one time", async () => {
  const { leave } = await queued("Two");
  const next = page().chat.open("s1").composer;
  await pass(0);
  locks.refuseWaiting();
  await pass(0);
  leave();
  await pass(0);
  assert.equal(text(next), "Two");
});


test("messages that wait in a conversation the page has forgotten are in its box when it is opened again", async () => {
  const { box, chat, rows } = await queued("Two");
  box.write("half");
  const socket = last();
  chat.open("s2");
  await pass(0);
  finished("s1", socket);
  for (let count = 0; count < 25; count += 1) {
    rows[`x${count}`] = detail(`x${count}`);
    chat.open(`x${count}`);
    await pass(0);
  }
  const back = chat.open("s1");
  await pass(0);
  assert.deepEqual([waiting(back), text(back.composer)], [[], "Two\n\nhalf"]);
  assert.deepEqual(started(), ["One"]);
});