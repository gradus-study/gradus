// MIT-licensed project file (not derived from DeepTutor sources).
// Writing a message and sending it with one call. First where words or files could get lost.
import assert from "node:assert/strict";

import { afterEach, beforeEach, test } from "node:test";


import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";

import type { Composer } from "../../core/composer/composer";

import { commands, detail, page as openPage, phase, talk, texts } from "../core/chat-page";

import { last, pass, Socket, standInBrowser, standInLocks, type Json } from "../core/stand-ins";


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
export { Upload, leaves, locks, leaveAll, page, reload, open, prepared, text, items, pdf, started, named, refuse, asksBack, versionRunning, firstAsked, unsent, queued, waiting, finished, read, picture, quoted, rewordable, tell, asked, realRequest, realFetch, why, so };
