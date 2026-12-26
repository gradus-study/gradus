// MIT-licensed project file (not derived from DeepTutor sources).
// Writing a message and sending it with one call. First where words or files could get lost.
import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";
import type { Composer } from "../../core/composer/composer";
import { commands, detail, page as openPage, phase, talk, texts } from "./chat-page";
import { last, pass, Socket, standInBrowser, standInLocks, type Json } from "./stand-ins";

standInBrowser();

/** The server takes a file when the test says so. */
class Upload {
  static all: Upload[] = [];
  static deleted: string[] = [];
  upload = {};
  status = 201;
  response: unknown = null;
  onload?: () => void;
  onloadend?: () => void;
  onerror?: () => void;
  onabort?: () => void;
  open() { Upload.all.push(this); }
  setRequestHeader() {}
  send() {}
  abort() { this.onabort?.(); }
  async arrive(id: string, expires_at = 50_000) {
    this.response = {
      upload_id: id, filename: `${id}.pdf`, mime_type: "application/pdf", size_bytes: 1, expires_at,
    };
    this.onload?.();
    this.onloadend?.();
    await pass(0);
  }
  async fail() {
    this.onerror?.();
    this.onloadend?.();
    await pass(0);
  }
}
const [realRequest, realFetch] = [globalThis.XMLHttpRequest, globalThis.fetch];
let leaves: (() => void)[] = [];
let locks: ReturnType<typeof standInLocks>;
const leaveAll = () => leaves.splice(0).forEach((leave) => leave());
beforeEach(() => {
  locks = standInLocks();
  [Upload.all, Upload.deleted] = [[], []];
  globalThis.XMLHttpRequest = Upload as unknown as typeof XMLHttpRequest;
  globalThis.fetch = (async (url: string, init?: RequestInit) => {
    if (init?.method === "DELETE") Upload.deleted.push(String(url).split("?")[0].split("/").at(-1)!);
    return new Response("{}");
  }) as typeof fetch;
});
afterEach(async () => {
  leaveAll();
  // Only a few run at once.
  Upload.all.forEach((upload) => upload.onabort?.());
  await prepared();
  locks.remove();
  [globalThis.XMLHttpRequest, globalThis.fetch] = [realRequest, realFetch];
});

function page(over: Parameters<typeof openPage>[0] = {}) {
  const at = openPage(over);
  leaves.push(at.leave);
  return at;
}
/** The same tab, loaded again. */
function reload() {
  leaveAll();
  return page();
}
async function open(id = "s1", rows: Json = {}) {
  const at = page();
  Object.assign(at.rows, rows);
  const conversation = at.chat.open(id);
  await pass(0);
  return { ...at, at: conversation, box: conversation.composer };
}
/** Reading the server's limits takes more than timers. */
const prepared = async () => {
  for (let turn = 0; turn < 10; turn += 1) await new Promise(setImmediate);
};
const text = (box: Composer) => box.state.get().text;
const items = (box: Composer) => box.state.get().items.map(({ name, state }) =>
  [name, "code" in state ? state.code : state.is]);
const pdf = (name = "a.pdf", size = 1) =>
  Object.defineProperty(new File(["x"], name, { type: "application/pdf" }), "size", { value: size });
const started = () => commands("start_turn").map(({ content }) => content);
const named = (id = "s1", socket = last()) =>
  socket.receive(1, "session", { session_id: id, turn_id: "t1" }, "", { session_id: id });
const refuse = (error_code: string, metadata: Json = {}, socket = last()) => socket.receive(
  0, "protocol_error", metadata, "", { error_code, message: "Not now.", retryable: true });
const asksBack = {
  tool_call_id: "c", tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } },
};
/** Another version of the question is being written while the first one is on screen. */
async function versionRunning() {
  const all = await open();
  await all.at.editQuestion(all.at.messages.get()[0].key, "Why really?");
  await pass(200);
  named();
  all.at.showVersion(1);
  return all;
}
/** A new conversation with its first question on the way. */
async function firstAsked() {
  const at = page();
  const first = at.chat.start();
  first.composer.write("Why?");
  await first.composer.send();
  await pass(200);
  return { ...at, first, socket: last() };
}
const unsent = (at: { messages: { get(): readonly { state: string; text: string }[] } }) =>
  at.messages.get().filter(({ state }) => state === "unsent").map((message) => message.text);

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

/** An answer is being written, and these wait behind it. */
async function queued(...words: string[]) {
  const all = await open();
  all.box.write("One");
  await all.box.send();
  await pass(200);
  named();
  await pass(0);
  for (const each of words) {
    all.box.write(each);
    assert.equal(await all.box.send(), true);
  }
  return all;
}
const waiting = (at: { status: { get(): { waiting: { text: string }[] } } }) =>
  at.status.get().waiting.map((message) => message.text);
const finished = (id = "s1", socket = last()) =>
  socket.receive(2, "done", { status: "completed" }, "", { session_id: id, turn_id: "t1" });
const read = (id: string) => last().receive(2, "progress",
  { trace_kind: "user_input", user_inputs: [{ command_id: id, content: "x" }] });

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

const picture = { type: "image", filename: "a.png", mime_type: "image/png", id: "f1", url: "/f/a.png" };
const quoted = { type: "quote", filename: "quote.md", extracted_text: "A line." };
/** A question with a picture and a quote, and something half written in the box. */
async function rewordable() {
  const [question, answer] = talk;
  const all = await open("s1", {
    s1: detail("s1", [{ ...question, attachments: [picture, quoted] }, answer] as typeof talk),
  });
  const [{ key }] = all.at.messages.get();
  all.box.write("half");
  all.box.addFiles([pdf()]);
  await prepared();
  return { ...all, key };
}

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

/** Tell the pages what is stored now, as the browser does. */
const tell = () => {
  const { localStorage } = window;
  for (let index = 0; index < localStorage.length; index += 1) {
    const key = localStorage.key(index)!;
    window.dispatchEvent(Object.assign(new Event("storage"), {
      key, newValue: localStorage.getItem(key),
    }));
  }
};
const [why, so] = talk;
const asked = { ...why, id: 3, content: "And then?", parent_message_id: 2 } as typeof why;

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
