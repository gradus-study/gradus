// MIT-licensed project file (not derived from DeepTutor sources).
// What the student has not sent yet, across reloads, tabs, accounts and conversations.
import assert from "node:assert/strict";
import { afterEach, beforeEach, mock, test } from "node:test";

import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";
import { createDrafts, type Draft } from "../../core/composer/drafts";
import {
  fileToPendingAttachment, fromDraftAttachment, toDraftAttachment,
} from "../../core/composer/pending-files";
import { quoteAttachment } from "../../core/turn/quote-attachments";
import { pass, standInBrowser } from "./stand-ins";

standInBrowser();

const signIn = (user: string) =>
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: user });
/** What the browser has yet to tell the tabs. */
let news: { key: string; newValue: string | null }[] = [];
let isFull = false;
let ends: (() => void)[] = [];
const realRequest = globalThis.XMLHttpRequest;

/** The server takes a file when the test says so. */
class Upload {
  static all: Upload[] = [];
  upload = {};
  status = 201;
  response: unknown = null;
  onload?: () => void;
  onloadend?: () => void;
  open() { Upload.all.push(this); }
  setRequestHeader() {}
  send() {}
  abort() {}
  async arrive(id: string) {
    this.response = {
      upload_id: id, filename: "a.pdf", mime_type: "application/pdf", size_bytes: 1,
      expires_at: 5_000,
    };
    this.onload?.();
    this.onloadend?.();
    await pass(0);
  }
}

beforeEach(() => {
  const storage = window.localStorage;
  const { setItem, removeItem } = storage;
  storage.setItem = (key, value) => {
    if (isFull) throw new Error("full");
    setItem(key, value);
    news.push({ key, newValue: value });
  };
  storage.removeItem = (key) => {
    removeItem(key);
    news.push({ key, newValue: null });
  };
  news = [];
  isFull = false;
  Upload.all = [];
  globalThis.XMLHttpRequest = Upload as unknown as typeof XMLHttpRequest;
  signIn("x");
});
afterEach(() => {
  ends.forEach((end) => end());
  ends = [];
  globalThis.XMLHttpRequest = realRequest;
});

/** A page just loaded; another call is another tab, or the page after a reload. */
function tab() {
  const drafts = createDrafts();
  ends.push(drafts.begin());
  return drafts;
}
/** The browser tells every tab; a page ignores what it wrote itself. */
const tell = () => news.splice(0).forEach((item) =>
  void window.dispatchEvent(Object.assign(new Event("storage"), item)));
const text = (draft: Draft) => draft.content.get().text;
const send = (draft: Draft) => draft.arrived(draft.take());
const files = (draft: Draft) =>
  draft.content.get().attachments.map(({ filename, stored }) => [filename, stored?.id]);
const pdf = () => fileToPendingAttachment(new File(["x"], "a.pdf", { type: "application/pdf" }));

test("a reload finds the last letter, the quote and the caret, and each of them once", () => {
  const draft = tab().open("s1");
  draft.change({ text: "Why is", selection: { anchor: 6, head: 6 } });
  draft.change({ attachments: [quoteAttachment("A line.")!] });
  draft.change({ text: "Why was", selection: { anchor: 5, head: 5 } });
  const { content } = tab().open("s1");
  assert.equal(content.get().text, "Why was");
  assert.deepEqual(content.get().selection, { anchor: 5, head: 5 });
  assert.deepEqual(content.get().attachments.map((item) => item.text), ["A line."]);
});

test("each conversation has its own, also while another is shown", () => {
  const drafts = tab();
  const first = drafts.open("s1");
  first.change({ text: "about 1" });
  drafts.open("s2").change({ text: "about 2" });
  first.change({ text: "more about 1" });
  assert.equal(drafts.open("s1"), first);
  const after = tab();
  assert.deepEqual(["s1", "s2", null].map((id) => text(after.open(id))),
    ["more about 1", "about 2", ""]);
});

test("an upload that ends while another conversation is open belongs to its own", async () => {
  const drafts = tab();
  const first = drafts.open("s1");
  first.change({ attachments: [pdf()] });
  const other = drafts.open("s2");
  await Upload.all[0].arrive("u1");
  assert.deepEqual([files(first), files(other)], [[["a.pdf", "u1"]], []]);
  assert.deepEqual(files(tab().open("s1")), [["a.pdf", "u1"]]);
});

test("a reload during an upload still names the file, which then has to be added again", () => {
  tab().open("s1").change({ attachments: [pdf()] });
  const [item] = tab().open("s1").content.get().attachments;
  assert.equal(item.filename, "a.pdf");
  // On the page that has the upload it goes on; anywhere else only the name is left.
  assert.equal(fromDraftAttachment({ ...item, uploadKey: "of the page before" }), null);
});

test("a file that an earlier message has as well stays marked, so that nothing deletes it", () => {
  const file = { type: "file", filename: "a.pdf", stored: { id: "u1" }, inMessage: true };
  tab().open("s1").change({ attachments: [toDraftAttachment(file)] });
  const [item] = tab().open("s1").content.get().attachments;
  assert.equal(fromDraftAttachment(item)?.inMessage, true);
});

test("words stay on the page when the browser stores nothing, and are stored when it can", () => {
  const drafts = tab();
  const draft = drafts.open("s1");
  draft.change({ text: "one" });
  isFull = true;
  draft.change({ text: "one two" });
  assert.deepEqual([text(draft), draft.isKept.get()], ["one two", false]);
  drafts.open("s2");
  assert.equal(text(drafts.open("s1")), "one two");
  isFull = false;
  draft.change({ text: "one two three" });
  assert.equal(draft.isKept.get(), true);
  assert.equal(text(tab().open("s1")), "one two three");
});

test("a browser that refuses its storage, or has something else there, costs nothing but the copy", () => {
  tab().open("s1").change({ text: "old" });
  const [key] = news.map((item) => item.key);
  window.localStorage.setItem(key, "{broken");
  const draft = tab().open("s1");
  assert.equal(text(draft), "");
  draft.change({ text: "new" });
  assert.equal(text(tab().open("s1")), "new");
  Object.defineProperty(window, "localStorage", { get: () => { throw new Error("denied"); } });
  const denied = tab().open("s2");
  denied.change({ text: "here" });
  assert.deepEqual([text(denied), denied.isKept.get()], ["here", false]);
});

test("what was sent does not come back, unless it was not accepted", () => {
  const draft = tab().open("s1");
  draft.change({ text: "Why?", attachments: [quoteAttachment("A line.")!] });
  const sent = draft.take();
  assert.deepEqual([sent.text, sent.attachments.length], ["Why?", 1]);
  assert.equal(text(draft), "");
  draft.change({ text: "And", selection: { anchor: 3, head: 3 } });
  draft.putBack(sent);
  assert.equal(text(draft), "Why?\n\nAnd");
  assert.deepEqual(draft.content.get().selection, { anchor: 9, head: 9 });
  assert.equal(draft.content.get().attachments.length, 1);
  assert.equal(text(tab().open("s1")), "Why?\n\nAnd");
});

test("what was sent does not come back either when the browser is full", () => {
  const [a, b] = [tab().open("s1"), tab().open("s1")];
  a.change({ text: "one" });
  tell();
  b.change({ text: "one two" });
  tell();
  isFull = true;
  send(a);
  assert.equal(text(tab().open("s1")), "");
});

test("a message on its way is stored although there is no room for it twice", () => {
  const draft = tab().open("s1");
  draft.change({ text: "x".repeat(1_000) });
  const { setItem } = window.localStorage;
  window.localStorage.setItem = (key, value) => {
    const others = Array.from({ length: window.localStorage.length },
      (_, index) => window.localStorage.key(index)!).filter((name) => name !== key);
    const used = others.reduce((sum, name) => sum + window.localStorage.getItem(name)!.length, 0);
    if (used + value.length > 1_800) throw new Error("full");
    setItem(key, value);
  };
  draft.take();
  assert.equal(text(tab().open("s1")).length, 1_000);
});

test("words written while a new conversation gets its id go along", () => {
  const drafts = tab();
  const draft = drafts.open(null);
  draft.change({ text: "Why?" });
  send(draft);
  draft.change({ text: "And then?" });
  draft.named("s1");
  assert.equal(text(draft), "And then?");
  assert.equal(drafts.open("s1"), draft);
  assert.equal(text(drafts.open(null)), "");
  draft.change({ text: "And then what?" });
  const after = tab();
  assert.deepEqual([text(after.open("s1")), text(after.open(null))], ["And then what?", ""]);
});

test("a new conversation that gets its id keeps what another tab has written there", () => {
  const draft = tab().open(null);
  draft.change({ text: "Why?" });
  send(draft);
  draft.change({ text: "from here" });
  tab().open("s1").change({ text: "from there" });
  draft.named("s1");
  assert.equal(text(draft), "from there\n\nfrom here");
  assert.equal(text(tab().open("s1")), "from there\n\nfrom here");
});

test("a second new conversation starts empty while the first one still waits for its id", () => {
  const drafts = tab();
  const first = drafts.open(null);
  first.change({ text: "Why?" });
  // Nothing was sent: it is the same new conversation.
  assert.equal(drafts.open(null), first);
  send(first);
  first.change({ text: "for the first" });
  const second = drafts.open(null);
  assert.equal(text(second), "");
  second.change({ text: "for the second" });
  first.named("s1");
  const after = tab();
  assert.deepEqual([text(after.open("s1")), text(after.open(null))],
    ["for the first", "for the second"]);
});

test("nobody sees the words of another account, and they are there when it is back", () => {
  const drafts = tab();
  const draft = drafts.open("s1");
  draft.change({ text: "private" });
  // Being asked again is no change.
  updateRecoveryPrincipal(null);
  draft.change({ text: "private 2" });
  signIn("x");
  assert.equal(text(draft), "private 2");
  signIn("y");
  assert.equal(text(draft), "");
  draft.change({ text: "too late" });
  draft.putBack({ text: "late", selection: null, attachments: [] });
  draft.named("s2");
  assert.deepEqual([text(draft), text(drafts.open("s1")), text(drafts.open("s2"))], ["", "", ""]);
  signIn("x");
  assert.equal(text(drafts.open("s1")), "private 2");
});

test("a page that is signed out shows and stores no draft", () => {
  const drafts = tab();
  drafts.open("s1").change({ text: "private" });
  updateRecoveryPrincipal({ enabled: true, authenticated: false });
  const draft = drafts.open("s1");
  assert.equal(text(draft), "");
  draft.change({ text: "whose?" });
  assert.equal(draft.isKept.get(), false);
  signIn("x");
  assert.equal(text(drafts.open("s1")), "private");
});

test("two tabs, one written in after the other: both show the newest", () => {
  const [a, b] = [tab().open("s1"), tab().open("s1")];
  a.change({ text: "one" });
  tell();
  assert.equal(text(b), "one");
  b.change({ text: "one two" });
  b.change({ text: "one two three" });
  tell();
  assert.deepEqual([text(a), a.isKept.get()], ["one two three", true]);
  // Showing it is no change of one's own.
  a.change({ text: "one two three" });
  assert.equal(news.length, 0);
  send(b);
  tell();
  assert.deepEqual([text(a), text(tab().open("s1"))], ["", ""]);
});

test("two tabs that both changed it: each keeps its own, the last change is stored", () => {
  const [a, b] = [tab().open("s1"), tab().open("s1")];
  a.change({ text: "from a" });
  b.change({ text: "from b" });
  tell();
  assert.deepEqual([text(a), text(b)], ["from a", "from b"]);
  assert.deepEqual([a.isKept.get(), b.isKept.get()], [false, true]);
  assert.equal(text(tab().open("s1")), "from b");
  // Moving the caret changes nothing.
  a.change({ selection: { anchor: 0, head: 0 } });
  assert.equal(text(tab().open("s1")), "from b");
  a.change({ text: "from a again" });
  tell();
  assert.deepEqual([a.isKept.get(), b.isKept.get()], [true, false]);
  assert.equal(text(tab().open("s1")), "from a again");
});

test("sending in one tab leaves what another has written on its own", () => {
  const [a, b] = [tab().open("s1"), tab().open("s1")];
  a.change({ text: "from a" });
  b.change({ text: "from b" });
  tell();
  send(a);
  tell();
  assert.deepEqual([text(a), text(b), text(tab().open("s1"))], ["", "from b", "from b"]);
});

test("a new conversation that gets its id takes no words of another tab along", () => {
  const [a, b] = [tab().open(null), tab().open(null)];
  a.change({ text: "Why?" });
  tell();
  send(a);
  tell();
  assert.equal(text(b), "");
  b.change({ text: "something else" });
  a.named("s1");
  tell();
  const after = tab();
  assert.deepEqual([text(b), text(after.open(null)), text(after.open("s1"))],
    ["something else", "something else", ""]);
});

test("a file uploaded in one tab arrives in the other, and never over its words", async () => {
  const [a, b] = [tab().open("s1"), tab().open("s1")];
  a.change({ attachments: [pdf()] });
  tell();
  b.change({ text: "see the file" });
  tell();
  await Upload.all[0].arrive("u1");
  tell();
  assert.deepEqual([text(b), files(b)], ["see the file", [["a.pdf", "u1"]]]);

  a.change({ attachments: [pdf()] });
  b.change({ text: "from b" });
  tell();
  await Upload.all[1].arrive("u2");
  assert.deepEqual(files(a), [["a.pdf", "u2"]]);
  assert.equal(text(tab().open("s1")), "from b");
});

test("a page brought back by the browser catches up with what it was not told", () => {
  const [a, b] = [tab().open("s1"), tab().open("s1")];
  a.change({ text: "one" });
  tell();
  b.change({ text: "one two" });
  news = [];
  window.dispatchEvent(new Event("pageshow"));
  assert.equal(text(a), "one two");
});

test("emptied drafts do not pile up", () => {
  const [a, b] = [tab().open("s1"), tab().open("s1")];
  a.change({ text: "one" });
  tell();
  send(b);
  assert.equal(window.localStorage.length, 1);
  tab();
  assert.equal(window.localStorage.length, 1);
  mock.timers.tick(25 * 60 * 60 * 1000);
  tab();
  assert.equal(window.localStorage.length, 0);
  const alone = tab().open("s2");
  alone.change({ text: "one" });
  send(alone);
  assert.equal(window.localStorage.length, 0);
});

test("a first question that was refused is still there after looking at another conversation", () => {
  const drafts = tab();
  const draft = drafts.open(null);
  draft.change({ text: "Why?" });
  draft.putBack(draft.take());
  drafts.open("s1");
  assert.equal(text(drafts.open(null)), "Why?");
  assert.equal(text(tab().open(null)), "Why?");
});

test("an interface that opens a draft while the account changes gets nothing of the one before", () => {
  const drafts = tab();
  const before = drafts.open("s1");
  before.change({ text: "private" });
  const opened: Draft[] = [];
  const stop = before.content.subscribe(() => {
    if (!opened.length) opened.push(drafts.open("s1"));
  });
  signIn("y");
  stop();
  assert.equal(text(opened[0]), "");
  opened[0].change({ text: "of y" });
  signIn("x");
  assert.equal(text(drafts.open("s1")), "private");
});

test("a conversation that began in two tabs goes on in both, and no word of the other is lost", () => {
  const [a, b] = [tab(), tab()];
  const first = a.open(null);
  first.change({ text: "Why" });
  tell();
  b.open(null).change({ text: "Why?" });
  tell();
  send(first);
  tell();
  first.named("s1");
  tell();
  const there = b.open("s1");
  there.change({ text: "from b" });
  tell();
  assert.equal(text(first), "from b");
  first.change({ text: "from b, and a" });
  tell();
  assert.deepEqual([text(there), there.isKept.get()], ["from b, and a", true]);
});

test("what is written after sending is not taken for what was there before", () => {
  const [a, b] = [tab().open("s1"), tab().open("s1")];
  a.change({ text: "Why?" });
  tell();
  send(a);
  a.change({ text: "from a" });
  // This tab has not been told yet, and goes on with the question that was sent.
  b.change({ text: "Why? from b" });
  tell();
  assert.deepEqual([text(a), text(b)], ["from a", "Why? from b"]);
  assert.deepEqual([a.isKept.get(), b.isKept.get()], [false, true]);
});

test("words that go along to the conversation do not stay in the new one of another tab", () => {
  const [a, b] = [tab().open(null), tab().open(null)];
  a.change({ text: "Why" });
  tell();
  b.change({ text: "Why?" });
  tell();
  a.named("s1");
  tell();
  assert.deepEqual([text(a), text(b)], ["Why?", ""]);
  const after = tab();
  assert.deepEqual([text(after.open("s1")), text(after.open(null))], ["Why?", ""]);
});

test("a file that arrives while its text is put aside for a wording is stored with its place", async () => {
  const draft = tab().open("s1");
  const before = { text: "half", selection: null, attachments: [pdf()] };
  draft.change({ text: "Why?", rewording: { edit: { messageId: 1, parentMessageId: null }, before } });
  await Upload.all[0].arrive("u1");
  const { rewording } = tab().open("s1").content.get();
  assert.equal(rewording?.before.attachments[0].stored?.id, "u1");
});
