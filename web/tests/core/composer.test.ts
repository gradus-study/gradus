// MIT-licensed project file (not derived from DeepTutor sources).
// Writing a message and sending it with one call. First where words or files could get lost.
import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";
import type { Composer } from "../../core/composer/composer";
import { commands, detail, page as openPage, phase, talk, texts } from "./chat-page";
import { last, pass, Socket, standInBrowser, type Json } from "./stand-ins";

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
const leaveAll = () => leaves.splice(0).forEach((leave) => leave());
beforeEach(() => {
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
/** From now on this is another tab of the browser. */
const otherTab = () => {
  const { sessionStorage } = window;
  Object.assign(window, { sessionStorage: {
    length: 0, key: () => null, getItem: () => null, setItem() {}, removeItem() {},
  } });
  return () => void Object.assign(window, { sessionStorage });
};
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
  const back = otherTab();
  assert.equal(text(page().chat.open("s1").composer), "and this");
  back();
  const { composer } = reload().chat.open("s1");
  assert.deepEqual([text(composer), items(composer)],
    ["Go on\n\nand this", [["quote.md", "ready"]]]);
  assert.deepEqual(started(), ["Why really?"]);
  // Once only.
  composer.write("");
  assert.equal(text(reload().chat.open("s1").composer), "");
});

test("a tab that was closed on the way loses nothing either", async () => {
  const { box } = await versionRunning();
  box.write("Go on");
  void box.send();
  await pass(0);
  leaveAll();
  otherTab();
  // It could still be on its way then.
  await pass(4 * 60_000);
  assert.equal(text(page().chat.open("s1").composer), "");
  leaveAll();
  await pass(2 * 60_000);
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
  assert.match(text(reload().chat.start().composer), /And then\?/);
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
  assert.deepEqual([text(box), at.status.get().rewording, at.status.get().returned],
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
