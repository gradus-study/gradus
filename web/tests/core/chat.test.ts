// MIT-licensed project file (not derived from DeepTutor sources).
// The one entry that an interface needs, over a stand-in socket and server.
import assert from "node:assert/strict";
import { test } from "node:test";

import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";
import { createStore } from "../../core/store";
import type { LiveProposals } from "../../core/turn/messages";
import type { SessionDetail, SessionMessage } from "../../core/turn/session-message";
import {
  commands, detail, page, phase, talk, texts, twoVersions, type Conversation,
} from "./chat-page";
import { last, pass, saved, standInBrowser } from "./stand-ins";

standInBrowser();

type Asked = Parameters<Conversation["ask"]>[0];
const asksBack = {
  tool_call_id: "c", tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } },
};
const file = { type: "file", id: "f1", filename: "notes.pdf", upload: true };
const started = () => commands("start_turn").map(({ content }) => content);

test("opens a conversation, and says while it is being read", async () => {
  const { chat, leave } = page();
  const at = chat.open("s1");
  const seen: string[] = [];
  at.status.subscribe(() => seen.push(phase(at)));
  assert.deepEqual([phase(at), at.status.get().id, texts(at)], ["loading", "s1", []]);
  await pass(0);
  assert.deepEqual([phase(at), at.status.get().id, at.status.get().title, texts(at)],
    ["idle", "s1", "Title of s1", ["Why?", "So."]]);
  assert.deepEqual(seen, ["idle"]);
  assert.equal(chat.open("s1"), at);
  leave();
});

test("one that cannot be read, or not in time, can be opened again", async () => {
  let answer = () => Promise.reject<SessionDetail>(new Error("down"));
  const { chat, leave, rows } = page({ server: { getSession: () => answer() } });
  const at = chat.open("s1");
  await pass(0);
  assert.equal(phase(at), "unavailable");
  answer = () => new Promise(() => {});
  assert.equal(chat.open("s1"), at);
  assert.equal(phase(at), "loading");
  await pass(29_000);
  assert.equal(phase(at), "loading");
  await pass(2_000);
  assert.equal(phase(at), "unavailable");
  answer = async () => rows.s1;
  chat.open("s1");
  await pass(0);
  assert.deepEqual(texts(at), ["Why?", "So."]);
  leave();
});

test("shows what it still has of a conversation, also when it cannot be read again", async () => {
  let isDown = false;
  const { chat, leave, rows } = page({
    server: { getSession: async (id) => {
      if (isDown) throw new Error("down");
      return rows[id];
    } },
  });
  chat.open("s1");
  await pass(0);
  chat.start();
  isDown = true;
  const at = chat.open("s1");
  assert.deepEqual([phase(at), texts(at)], ["idle", ["Why?", "So."]]);
  await pass(0);
  assert.equal(phase(at), "idle");
  leave();
});

test("a conversation left while it was being read does not come back", async () => {
  let answer = (_: SessionDetail) => {};
  const { chat, leave, rows } = page({
    server: { getSession: (id) => id === "s2" ? Promise.resolve(rows.s2)
      : new Promise((resolve) => void (answer = resolve)) },
  });
  const left = chat.open("s1");
  const at = chat.open("s2");
  await pass(0);
  answer(rows.s1);
  await pass(0);
  assert.deepEqual([phase(left), phase(at), at.status.get().id], ["loading", "idle", "s2"]);
  assert.equal((await at.ask({ text: "Here" })).text, true);
  leave();
});

test("a new conversation keeps its key and its object when the server gives it an id", async () => {
  const { chat, leave } = page();
  const at = chat.start({ books: ["Signals"] });
  const { key } = at;
  assert.deepEqual([phase(at), at.status.get().id, at.status.get().learning], ["idle", null, null]);
  assert.deepEqual(at.settings.get(),
    { books: ["Signals"], persona: "", model: null, webSearch: true });
  await at.ask({ text: "Why?" });
  await pass(200);
  last().receive(1, "session", { session_id: "s9", turn_id: "t1" }, "", { session_id: "s9" });
  last().receive(2, "content", {}, "So.", { session_id: "s9" });
  assert.deepEqual([at.key, at.status.get().id, phase(at)], [key, "s9", "answering"]);
  assert.deepEqual(texts(at), ["Why?", "So."]);
  assert.equal(chat.open("s9"), at);
  leave();
});

test("a new conversation in learning mode begins as it is told", () => {
  const { chat, leave } = page();
  assert.deepEqual(chat.start({ mode: "learning" }).status.get().learning,
    { mode: "study", pathId: null });
  assert.deepEqual(
    chat.start({ mode: "learning", begin: "outline", pathId: "p" }).status.get().learning,
    { mode: "outline", pathId: "p" });
  assert.equal(chat.start({ webSearch: false }).settings.get().webSearch, false);
  leave();
});

test("an old conversation stays as it was last, and its answer goes on arriving", async () => {
  const { chat, leave } = page();
  const old = chat.open("s1");
  await pass(0);
  await old.ask({ text: "And then?" });
  await pass(200);
  const socket = last();
  socket.receive(1, "session", { session_id: "s1", turn_id: "t1" });
  assert.deepEqual([...chat.answering.get()], ["s1"]);
  const running = chat.answering.get();
  chat.open("s2");
  await pass(0);
  const [messages, status] = [old.messages.get(), old.status.get()];
  socket.receive(2, "content", {}, "Then this.");
  assert.equal(chat.answering.get(), running);
  assert.deepEqual([old.messages.get(), old.status.get()], [messages, status]);
  socket.receive(3, "done",
    { status: "completed", user_message_id: 3, assistant_message_id: 4, parent_message_id: 2 });
  assert.deepEqual([...chat.answering.get()], []);
  assert.equal(texts(chat.open("s1")).at(-1), "Then this.");
  leave();
});

test("tells of the phases of a turn, and counts the ones that ended", async () => {
  const { chat, leave } = page();
  const at = chat.open("s1");
  await pass(0);
  const seen: string[] = [];
  at.status.subscribe(() => seen.at(-1) !== phase(at) && seen.push(phase(at)));
  await at.ask({ text: "And then?" });
  await pass(200);
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "tool_result", asksBack);
  assert.equal(phase(at), "waitingForStudent");
  await pass(100);
  last().receive(3, "progress", { ask_user_resolved: true, ask_user_tool_call_id: "c" });
  assert.deepEqual([phase(at), at.status.get().endedTurns, at.status.get().canAnswerAgain],
    ["answering", 0, false]);
  await pass(100);
  last().receive(4, "content", {}, "This.");
  last().receive(5, "done",
    { status: "completed", user_message_id: 3, assistant_message_id: 4, parent_message_id: 2 });
  await pass(0);
  assert.deepEqual([phase(at), at.status.get().endedTurns, at.status.get().canAnswerAgain],
    ["idle", 1, true]);
  assert.deepEqual(seen,
    ["sending", "answering", "waitingForStudent", "answering", "idle"]);
  leave();
});

test("what has not changed stays the same object, and nobody is told", async () => {
  const { chat, leave } = page();
  const at = chat.open("s1");
  await pass(0);
  const [first] = at.messages.get();
  const told = { status: 0, settings: 0 };
  await at.ask({ text: "And then?" });
  await pass(200);
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "content", {}, "Then");
  at.status.subscribe(() => void (told.status += 1));
  at.settings.subscribe(() => void (told.settings += 1));
  const before = at.messages.get();
  last().receive(3, "content", {}, " this.");
  assert.notEqual(at.messages.get(), before);
  assert.equal(at.messages.get()[0], first);
  assert.deepEqual(told, { status: 0, settings: 0 });
  leave();
});

test("shows course proposals only when it is told how they stand", async () => {
  const proposal = { proposal_id: "c1", kind: "create", status: "open", suggested_name: "Signals" };
  const courseProposals = createStore<LiveProposals | null>(null);
  const { chat, leave, rows } = page({ courseProposals });
  const event = { type: "progress", source: "chat", stage: "", content: "", seq: 1, timestamp: 1,
    session_id: "s1", turn_id: "t1", metadata: { tm_course_proposal: proposal } };
  rows.s1 = detail("s1", [talk[0], { ...talk[1], events: [event] } as unknown as SessionMessage]);
  const at = chat.open("s1");
  await pass(0);
  const isShown = () => at.messages.get()[1].parts.some(({ kind }) => kind === "courseProposal");
  assert.equal(isShown(), false);
  courseProposals.set({});
  assert.equal(isShown(), true);
  courseProposals.set({ c1: { status: "accepted" } });
  assert.equal(isShown(), false);
  leave();
});

test("after another account has taken over, nothing of the last one is left", async () => {
  const { chat, leave, notices } = page();
  const old = chat.open("s1");
  await pass(0);
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "other" });
  await pass(0);
  assert.deepEqual([texts(old), old.status.get().title, phase(old)], [[], "", "accountChanged"]);
  assert.deepEqual(notices, [{ code: "accountChanged" }]);
  assert.deepEqual(await old.ask({ text: "Mine" }), { text: false, files: false });
  const at = chat.start();
  assert.deepEqual([at === old, phase(at)], [false, "idle"]);
  assert.equal((await at.ask({ text: "Theirs" })).text, true);
  leave();
});

test("what comes while a question is on its way waits, and is not sent beside it", async () => {
  const { chat, leave } = page();
  const at = chat.open("s1");
  await pass(0);
  assert.deepEqual(await at.ask({ text: " " }), { text: false, files: false });
  const taken = [at.ask({ text: "One" }), at.ask({ text: "Two" })];
  assert.equal(phase(at), "sending");
  assert.deepEqual(await Promise.all(taken), Array(2).fill({ text: true, files: true }));
  await at.ask({ text: "Three", files: [file] });
  await pass(500);
  assert.deepEqual(started(), ["One"]);
  assert.deepEqual(at.status.get().waiting.map(({ text, state }) => [text, state]),
    [["Two", "waiting"], ["Three", "waiting"]]);
  // Words alone are for the running turn to read; a file needs a turn of its own.
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  await pass(200);
  assert.deepEqual(commands("user_input").map(({ content }) => content), ["Two"]);
  last().receive(2, "done",
    { status: "completed", user_message_id: 3, assistant_message_id: 4, parent_message_id: 2 });
  await pass(500);
  assert.deepEqual(started(), ["One", "Two"]);
  leave();
});

/** A conversation whose files go up when the test says so. */
async function uploading(next: Asked = { text: "Then this" }) {
  let settle = (_: boolean) => {};
  const { chat, ...rest } = page({ server: {
    uploadInlineFiles: (files) => new Promise((resolve, reject) => void (settle = (isUp) =>
      isUp ? resolve(files.map(() => ({ ...file }))) : reject(new Error("down")))),
  } });
  const at = chat.open("s1");
  await pass(0);
  const first = at.ask({ text: "With a file", files: [{ type: "file", base64: "AA==" }] });
  const second = at.ask(next);
  await pass(0);
  assert.deepEqual([phase(at), at.status.get().waiting.map(({ text }) => text), started()],
    ["sending", [next.text], []]);
  return { ...rest, at, first, second, settle: (isUp: boolean) => settle(isUp) };
}
const [all, nothing] = [true, false].map((is) => ({ text: is, files: is }));

test("what is asked while files go up waits for the question they belong to", async () => {
  const { at, first, second, settle, leave } = await uploading();
  settle(true);
  await pass(500);
  assert.deepEqual([await first, await second], [all, all]);
  assert.deepEqual([started(), texts(at).slice(2)], [["With a file"], ["With a file", ""]]);
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "done",
    { status: "completed", user_message_id: 3, assistant_message_id: 4, parent_message_id: 2 });
  await pass(500);
  assert.deepEqual(started(), ["With a file", "Then this"]);
  leave();
});

for (const next of [
  { text: "Then this" }, { text: "Then this", files: [file] }, { text: "With a file" },
]) {
  const title = `"${next.text}"${next.files ? " with one" : ""}`;
  test(`a question whose files do not arrive is not taken, and ${title} goes`, async () => {
    const { at, first, second, settle, problems, leave } = await uploading(next);
    settle(false);
    await pass(500);
    assert.deepEqual([await first, await second], [nothing, all]);
    assert.deepEqual(problems, [{ code: "filesNotUploaded" }]);
    assert.deepEqual([started(), texts(at)], [[next.text], ["Why?", "So.", next.text, ""]]);
    leave();
  });
}

const down = () => Promise.reject(new Error("down"));
const withFile = { text: "Look", files: [{ type: "file", base64: "AA==" }] };
/** Rows with the same words and a file, that are not the question on its way. */
const lookAlikes: Record<string, (at: Conversation, rows: Record<string, SessionDetail>) => void> = {
  "one from another page": (_, rows) => {
    rows.s1 = detail("s1", [...talk, { ...saved(3, "user", "Look", 2), attachments: [file] }], {
      status: "running", updated_at: Date.now() / 1000, active_turns: [{ id: "t5", turn_id: "t5" }],
    } as Partial<SessionDetail>);
  },
  "one that was stopped before the server gave it an id": () =>
    last().receive(1, "done", { status: "cancelled" }),
  "one that was not sent, and is there again after reading": () =>
    last().receive(0, "protocol_error", {}, "",
      { error_code: "invalid_command", message: "Not now.", retryable: true }),
};
for (const [name, prepare] of Object.entries(lookAlikes)) {
  test(`a question is not taken because of ${name}`, async () => {
    const { chat, leave, rows } = page({ server: {
      uploadInlineFiles: () => new Promise((resolve) => setTimeout(resolve, 1_000)).then(down),
    } });
    const before = chat.open("s1");
    await pass(0);
    if (name !== "one from another page") await before.ask({ text: "Look", files: [file] });
    await pass(200);
    prepare(before, rows);
    chat.start();
    const at = chat.open("s1");
    const taken = at.ask(withFile);
    await pass(500);
    assert.ok(texts(at).includes("Look"));
    await pass(1_000);
    assert.deepEqual(await taken, nothing);
    leave();
  });
}

test("asks for the running answer again after three minutes without news", async () => {
  const { chat, leave } = page({ answerTimeoutMs: undefined });
  const at = chat.open("s1");
  await pass(0);
  await at.ask({ text: "And then?" });
  await pass(200);
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  const asked = () => commands("resume_from").length;
  await pass(10_000);
  const before = asked();
  await pass(160_000);
  assert.equal(asked(), before);
  await pass(30_000);
  assert.equal(asked(), before + 1);
  leave();
});

for (const isStopped of [true, false]) {
  const title = `keeps the order while another version ${isStopped ? "is being" : "cannot be"} stopped`;
  test(title, async () => {
    const { chat, leave, rows } = page();
    rows.s3 = detail("s3", twoVersions.slice(0, 3), {
      status: "waiting_input", active_turns: [{ id: "t1", turn_id: "t1" }],
      preferences: { selected_branches: { null: 1 } },
    } as object);
    const at = chat.open("s3");
    await pass(200);
    last().receive(1, "tool_result", asksBack, "", { session_id: "s3" });
    assert.deepEqual([phase(at), at.status.get().isOtherVersionRunning], ["idle", true]);
    const [one, two] = [at.ask({ text: "One" }), at.ask({ text: "Two" })];
    await pass(200);
    assert.deepEqual([phase(at), at.status.get().waiting.map(({ text }) => text), started()],
      ["sending", ["Two"], []]);
    const [stop] = commands("cancel_turn");
    if (isStopped) {
      last().receive(0, "command_ack", {}, "",
        { command_type: "cancel_turn", command_id: stop.command_id, accepted: true });
      last().receive(2, "done", { status: "cancelled" }, "", { session_id: "s3" });
    }
    await pass(isStopped ? 500 : 16_000);
    assert.deepEqual([await one, await two], [isStopped ? all : nothing, all]);
    assert.deepEqual(started(), isStopped ? ["One"] : []);
    assert.deepEqual(at.status.get().waiting.map(({ text }) => text), ["Two"]);
    leave();
  });
}

test("does nothing in a conversation that is not open any more", async () => {
  const { chat, leave } = page();
  const old = chat.open("s1");
  await pass(0);
  const at = chat.open("s2");
  // Also while the other one is still being read.
  assert.deepEqual(await old.ask({ text: "Lost" }), { text: false, files: false });
  await pass(0);
  assert.deepEqual(await old.ask({ text: "Lost" }), { text: false, files: false });
  await pass(500);
  assert.deepEqual([texts(at), commands("start_turn")], [[], []]);
  leave();
});

test("a question that the server refuses stands as unsent, and the reason is told", async () => {
  const { chat, leave, problems } = page();
  const at = chat.open("s1");
  await pass(0);
  await at.ask({ text: "And then?" });
  await pass(200);
  last().receive(0, "protocol_error", {}, "",
    { error_code: "invalid_command", message: "Not now.", retryable: true });
  assert.deepEqual([at.messages.get().at(-1)!.state, phase(at)], ["unsent", "idle"]);
  assert.equal(at.status.get().canAnswerAgain, false);
  assert.equal(problems.length, 1);
  leave();
});

test("is sending while files go up, and an old conversation does not hear how that ended", async () => {
  let fail = () => {};
  const { chat, leave } = page({ server: {
    uploadInlineFiles: () => new Promise((_, reject) => void (fail = () => reject(new Error("down")))),
  } });
  const old = chat.open("s1");
  await pass(0);
  const taken = old.ask({ text: "This?", files: [{ type: "file", base64: "AA==" }] });
  assert.equal(phase(old), "sending");
  const status = old.status.get();
  chat.open("s2");
  fail();
  await pass(0);
  assert.deepEqual(await taken, { text: false, files: false });
  assert.equal(old.status.get(), status);
  leave();
});

test("coming back to a running answer does not put the saved conversation in its place", async () => {
  const { chat, leave } = page();
  const old = chat.open("s1");
  await pass(0);
  await old.ask({ text: "And then?" });
  await pass(200);
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "content", {}, "Then this.");
  chat.open("s2");
  await pass(0);
  const at = chat.open("s1");
  await pass(0);
  assert.deepEqual([phase(at), texts(at).at(-1)], ["answering", "Then this."]);
  leave();
});

test("what is asked in a conversation opened while its tutor waits for an answer waits too", async () => {
  const { chat, leave, rows } = page();
  rows.s1 = detail("s1", talk, {
    status: "waiting_input", active_turns: [{ id: "t1", turn_id: "t1" }],
  } as object);
  const at = chat.open("s1");
  await pass(200);
  last().receive(1, "tool_result", asksBack, "", { session_id: "s1" });
  assert.equal(phase(at), "waitingForStudent");
  void at.ask({ text: "Something else" });
  await pass(200);
  assert.deepEqual(started(), []);
  leave();
});

test("a question after a stopped card is on its way, and does not wait for the student", async () => {
  const { chat, leave } = page();
  const at = chat.open("s1");
  await pass(0);
  await at.ask({ text: "And then?" });
  await pass(200);
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "tool_result", asksBack);
  last().receive(3, "done", { status: "cancelled" });
  await pass(200);
  await at.ask({ text: "Again" });
  assert.equal(phase(at), "sending");
  leave();
});

test("what waits goes out when the turn is completed, also with its card still open", async () => {
  const { chat, leave } = page();
  const at = chat.open("s1");
  await pass(0);
  await at.ask({ text: "And then?" });
  await pass(200);
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  await at.ask({ text: "With a file", files: [file] as never });
  last().receive(2, "tool_result", asksBack);
  last().receive(3, "done", { status: "completed" });
  await pass(500);
  assert.deepEqual(started(), ["And then?", "With a file"]);
  leave();
});
