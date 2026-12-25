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

standInBrowser();

const nothing = { text: false, files: false };
const all = { text: true, files: true };
const file = { type: "file", id: "f1", filename: "notes.pdf", upload: true };
/** A page with a conversation open. */
async function open(id = "s1", over: Parameters<typeof page>[0] = {}, rows: Json = {}) {
  const at = page(over);
  Object.assign(at.rows, rows);
  const conversation = at.chat.open(id);
  await pass(0);
  return { ...at, at: conversation };
}
const started = () => commands("start_turn").map(({ content }) => content);
const named = (seq = 1, turn_id = "t1") =>
  last().receive(seq, "session", { session_id: "s1", turn_id }, "", { turn_id });
const done = (seq: number, question = 3, over: Json = {}) => last().receive(seq, "done", {
  status: "completed", user_message_id: question, assistant_message_id: question + 1,
  parent_message_id: question - 1, ...over,
});
const refuse = (error_code = "start_turn_rejected", metadata: Json = {}) => last().receive(
  0, "protocol_error", metadata, "", { error_code, message: "Not now.", retryable: true });
const acknowledge = (type: string, accepted = true) => last().receive(0, "command_ack", {}, "", {
  command_type: type, command_id: commands(type).at(-1)!.command_id, accepted,
  ...(accepted ? {} : { error_code: "turn_not_active" }),
});
const down = () => Promise.reject(new Error("down"));
const refusal = { code: "refused", message: "Not now." } as const;
const asksBack = {
  tool_call_id: "c", tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } },
};
const asksTutor = (seq: number) => last().receive(seq, "tool_result", asksBack);
/** The key of the message with these words. */
const keyOf = ({ messages }: Conversation, text: string) => {
  const found = messages.get().find((message) => message.text === text);
  assert.ok(found, `no "${text}"`);
  return found.key;
};
const card = (at: Conversation): TutorQuestion => {
  const part = at.messages.get().at(-1)!.parts.find(({ kind }) => kind === "question");
  assert.ok(part?.kind === "question");
  return part.card;
};
const withEvent = (message: SessionMessage, type: string, metadata: Json) => ({
  ...message, events: [{ type, source: "chat", stage: "", content: "", seq: 1, timestamp: 1,
    session_id: "s1", turn_id: "t0", metadata }],
}) as unknown as SessionMessage;
const learning = (over: Json = {}) => ({ preferences: {
  workspace_mode: "mastery_path", mastery_session_mode: "study", mastery_path_id: "p", ...over,
} }) as Partial<SessionDetail>;
const outline = (config: Json | null = { depth: "deep" }) => ({ s1: detail("s1", [
  { ...talk[0], attachments: [file], capability: "deep_research", metadata: { request_snapshot: {
    content: "Why?", capability: "deep_research", enabledTools: ["paper_search"],
    knowledgeBases: ["Signals"], persona: "calm", historyReferences: ["s7"],
  } } } as unknown as SessionMessage,
  withEvent({ ...talk[1], capability: "deep_research" }, "result", {
    outline_preview: true, topic: "Filters", sub_topics: [{ title: "Poles", overview: "" }],
    research_config: config,
  }),
]) });
const poles = [{ title: "Zeros", overview: "Where" }, { title: " ", overview: "left out" }];

test("nothing done in an old conversation reaches the open one, or the server", async () => {
  const asked: string[] = [];
  const note = (name: string) => async () => {
    asked.push(name);
    throw new Error(name);
  };
  const { chat, leave, problems, rows } = await open("s3", {
    server: {
      updateBranchSelection: note("branch"), updateSessionTitle: note("title"),
      deleteMessage: note("delete"), getMessageTrace: note("steps"),
    },
    turnSettings: { changeLearningMode: note("mode") },
  });
  // The same rows, so that whatever got through would do something there.
  rows.s2 = detail("s2", twoVersions, learning());
  const old = chat.open("s3");
  const at = chat.open("s2");
  await pass(0);
  const shown = () => [at.messages.get(), at.status.get(), at.settings.get()];
  const before = shown();
  // Both conversations have it under this key.
  const key = keyOf(at, "Why not?");
  const question = { key: "k", intro: "", questions: [], answers: [], state: "open" } as const;
  const results = [
    old.ask({ text: "Lost" }), old.editQuestion(key, "Lost"), old.deleteQuestion(key),
    old.sendUnsent(key), old.discardUnsent(key), old.replyToTutor({ ...question, questions: [], answers: [] }, []),
    old.answerPractice("q", "4"), old.skipPractice("q", "Skip"), old.switchLearningMode("review"),
    old.startResearch(`answer:${key}`, poles), old.stop(), old.answerAgain(), old.rename("Lost"),
    old.showSteps(`answer:${key}`),
  ];
  old.takeBack("w");
  old.forgetEdit();
  old.showVersion(1);
  old.hideSteps(`answer:${key}`);
  old.change({ persona: "lost", webSearch: false });
  old.tookReturned();
  await pass(1_000);
  assert.deepEqual(await Promise.all(results), [
    nothing, false, false, false, false, "gone", false, false, false, false,
    undefined, undefined, undefined, undefined,
  ]);
  shown().forEach((value, index) => assert.equal(value, before[index]));
  assert.deepEqual([asked, problems, Socket.all.length], [[], [], 0]);
  leave();
});

test("asks a question with its files, and has it unsent when the server refuses", async () => {
  const { at, leave, problems } = await open();
  assert.deepEqual(await at.ask({ text: "  " }), nothing);
  assert.deepEqual(await at.ask({ text: "And this?", files: [file] }), all);
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([command.content, command.parent_message_id, command.tools,
    (command.attachments as Json[]).length], ["And this?", 2, ["reason"], 1]);
  refuse();
  assert.deepEqual(problems, [refusal]);
  const unsent = at.messages.get().at(-1)!;
  assert.deepEqual([unsent.text, unsent.state, phase(at)], ["And this?", "unsent", "idle"]);
  leave();
});

test("what comes while a question is on its way waits, and is not sent beside it", async () => {
  const { at, leave } = await open();
  const taken = [at.ask({ text: "One" }), at.ask({ text: "Two" })];
  assert.equal(phase(at), "sending");
  assert.deepEqual(await Promise.all(taken), [all, all]);
  await pass(500);
  assert.deepEqual(started(), ["One"]);
  assert.deepEqual(at.status.get().waiting.map(({ text, state }) => [text, state]),
    [["Two", "waiting"]]);
  // With a file it cannot be read by the running turn.
  assert.deepEqual(await at.ask({ text: "Three", files: [file] }), all);
  named();
  await pass(200);
  assert.deepEqual(commands("user_input").map(({ content }) => content), ["Two"]);
  const [two, three] = at.status.get().waiting;
  at.takeBack(two.id);
  assert.deepEqual(at.status.get().waiting.map(({ id }) => id), [three.id]);
  assert.equal(commands("user_input").at(-1)!.withdraw, two.id);
  done(2);
  await pass(500);
  assert.deepEqual(started(), ["One", "Three"]);
  leave();
});

test("a message goes back to the composer when its files are refused, and from there on", async () => {
  // One that was not an edit goes on below, and one that was takes the place of its question.
  for (const isEdit of [false, true]) {
    Socket.all = [];
    const again = await open("s3");
    const question = keyOf(again.at, "Why not?");
    if (isEdit) await again.at.editQuestion(question, "Look");
    else await again.at.ask({ text: "Look", files: [file] });
    await pass(200);
    refuse("attachment_unavailable", { attachments: [{ id: "f1" }] });
    assert.deepEqual(again.at.status.get().returned, {
      text: "Look", files: [], refused: isEdit ? [] : ["notes.pdf"], ...(isEdit ? { edits: question } : {}),
    });
    again.at.tookReturned();
    assert.equal(again.at.status.get().returned, null);
    await again.at.ask({ text: "Look again" });
    await pass(200);
    const sent = commands("start_turn").at(-1)!;
    assert.deepEqual([sent.content, sent.edited_message_id ?? null, sent.parent_message_id],
      ["Look again", isEdit ? 3 : null, isEdit ? null : 4]);
    again.leave();
  }
});

/** The student is back in the first version while the second is being answered. */
async function waitingVersion() {
  // Its key is not made of its id.
  const question = { ...talk[0], metadata: { client_submission_id: "sub" } };
  const all = await open("s1", {}, { s1: detail("s1", [question, talk[1]]) });
  await all.at.editQuestion(keyOf(all.at, "Why?"), "Why really?");
  await pass(200);
  named();
  all.at.showVersion(1);
  return all;
}

test("a message that waited comes back when its files do not arrive", async () => {
  const { at, leave, problems } = await open("s1", { server: { uploadInlineFiles: down } });
  await at.ask({ text: "One" });
  await pass(200);
  named();
  const files = [{ type: "file", filename: "old.png", mime_type: "image/png", base64: "AA==" }];
  assert.deepEqual(await at.ask({ text: "Look", files }), all);
  done(2);
  await pass(500);
  assert.deepEqual(problems, [{ code: "filesNotUploaded" }]);
  assert.deepEqual(at.status.get().returned, { text: "Look", files, refused: null });
  assert.deepEqual([started(), at.status.get().waiting], [["One"], []]);
  leave();
});

test("messages that come back one after another are all there", async () => {
  const { at, leave } = await open("s1", { server: { uploadInlineFiles: down } });
  await at.ask({ text: "One" });
  await pass(200);
  named();
  const files = ["a", "b"].map((filename) => ({
    type: "file", filename, mime_type: "image/png", base64: "AA==",
  }));
  await at.ask({ text: "Look", files: [files[0]] });
  await at.ask({ text: "And here", files: [files[1]] });
  done(2);
  await pass(1_000);
  assert.deepEqual(at.status.get().returned, { text: "Look\nAnd here", files, refused: null });
  leave();

  Socket.all = [];
  const { at: other, leave: leaveOther } = await open("s3");
  const question = keyOf(other, "Why not?");
  for (const words of ["First", "First", "Second"]) {
    await other.editQuestion(question, words);
    await pass(200);
    refuse("attachment_unavailable");
  }
  assert.deepEqual(other.status.get().returned,
    { text: "First\nSecond", files: [], refused: [], edits: question });
  // Not all of it is about that question now.
  await other.ask({ text: "Third", files: [file] });
  await pass(200);
  refuse("attachment_unavailable", { attachments: [{ id: "f1" }] });
  assert.deepEqual(other.status.get().returned,
    { text: "First\nSecond\nThird", files: [], refused: ["notes.pdf"] });
  leaveOther();
});

test("what came back goes where it was to go only once, and not when that is dropped", async () => {
  for (const isDropped of [false, true]) {
    Socket.all = [];
    const { at, leave } = await open("s3");
    await at.editQuestion(keyOf(at, "Why not?"), "Look");
    await pass(200);
    refuse("attachment_unavailable");
    at.tookReturned();
    if (isDropped) at.forgetEdit();
    await at.ask({ text: "Look again" });
    await pass(200);
    last().receive(1, "session", { session_id: "s3", turn_id: "t1" }, "", { session_id: "s3" });
    last().receive(2, "done", {
      status: "completed", user_message_id: 5, assistant_message_id: 6,
      parent_message_id: isDropped ? 4 : null,
    }, "", { session_id: "s3" });
    await at.ask({ text: "And then?" });
    await pass(200);
    assert.deepEqual(commands("start_turn").slice(1).map((command) => command.edited_message_id ?? null),
      [isDropped ? null : 3, null]);
    leave();
  }
});

/** A new wording of "Why not?" came back to the composer. */
async function reworded(over?: Parameters<typeof page>[0]) {
  const page = await open("s3", over);
  await page.at.editQuestion(keyOf(page.at, "Why not?"), "Look");
  await pass(200);
  refuse("attachment_unavailable");
  page.at.tookReturned();
  return page;
}

test("a wording that came back is forgotten with the version or the question it was for", async () => {
  for (const isDeleted of [false, true]) {
    Socket.all = [];
    const { at, leave, rows } = await reworded({ server: { deleteMessage: async () =>
      ({ detachedThreadIds: [], deletedMessageIds: [3, 4] }) } });
    rows.s3 = detail("s3", talk);
    if (isDeleted) assert.equal(await at.deleteQuestion(keyOf(at, "Why not?")), true);
    else {
      at.showVersion(1);
      at.showVersion(3);
    }
    await at.ask({ text: "Something else" });
    await pass(200);
    const sent = commands("start_turn").at(-1)!;
    assert.deepEqual([sent.content, sent.edited_message_id ?? null], ["Something else", null]);
    leave();
  }
});

test("a wording that came back knows a question the page has no saved id for", async () => {
  const { at, chat, leave, rows } = await open();
  await at.ask({ text: "And then?" });
  await pass(200);
  named();
  // The end of the turn does not arrive, so the page does not learn the ids.
  void at.stop();
  await pass(0);
  acknowledge("cancel_turn");
  await pass(20_000);
  const { client_submission_id } = commands("start_turn")[0];
  rows.s1 = detail("s1", [...talk,
    { ...saved(3, "user", "And then?", 2), metadata: { client_submission_id } }]);
  const question = keyOf(at, "And then?");
  assert.equal(at.messages.get().find(({ key }) => key === question)!.id, null);
  assert.equal(await at.editQuestion(question, "Look"), true);
  await pass(200);
  refuse("attachment_unavailable");
  assert.equal(at.status.get().returned?.edits, question);
  at.tookReturned();
  assert.equal(at.status.get().rewording, question);
  await at.ask({ text: "Look again" });
  await pass(200);
  const sent = commands("start_turn").at(-1)!;
  assert.deepEqual([sent.content, sent.edited_message_id], ["Look again", 3]);
  assert.equal(at.status.get().rewording, null);
  // The second time it is still known.
  refuse("attachment_unavailable");
  assert.equal(at.status.get().returned?.edits, question);
  at.tookReturned();
  assert.equal(at.status.get().rewording, question);
  chat.open("s2");
  leave();
});

test("words for two questions in the composer take the place of none", async () => {
  const { at, leave } = await open("s1", {}, { s1: detail("s1",
    [...talk, saved(3, "user", "Why not?", 2), saved(4, "assistant", "Hm.", 3)]) });
  const send = [
    () => at.editQuestion(keyOf(at, "Why?"), "Look"),
    () => at.editQuestion(keyOf(at, "Why not?"), "And here"),
  ];
  const rewording = [];
  for (const once of send) {
    await once();
    await pass(200);
    refuse("attachment_unavailable");
    at.tookReturned();
    rewording.push(at.status.get().rewording);
  }
  assert.deepEqual(rewording, [keyOf(at, "Why?"), null]);
  leave();
});

test("tells which question the words in the composer are for", async () => {
  for (const leaves of ["forget", "version", "conversation"]) {
    Socket.all = [];
    const { at, chat, leave } = await reworded();
    assert.equal(at.status.get().rewording, keyOf(at, "Why not?"));
    if (leaves === "forget") at.forgetEdit();
    if (leaves === "version") at.showVersion(1);
    if (leaves === "conversation") chat.open("s2");
    const now = leaves === "conversation" ? chat.open("s3") : at;
    assert.equal(now.status.get().rewording, null, leaves);
    leave();
  }
});

test("a wording that came back does not wait behind something else", async () => {
  const { at, leave } = await reworded();
  const again = at.answerAgain();
  assert.deepEqual(await at.ask({ text: "Look again" }), nothing);
  assert.deepEqual(at.status.get().waiting, []);
  await pass(200);
  refuse("regenerate_busy");
  await again;
  await at.ask({ text: "Look again" });
  await pass(200);
  assert.equal(commands("start_turn").at(-1)!.edited_message_id, 3);
  leave();
});

test("what came back in one conversation stays when something does in another", async () => {
  const { at, chat, leave } = await open("s1", { server: { uploadInlineFiles: down } });
  await at.ask({ text: "Look", files: [file] });
  await pass(200);
  refuse("attachment_unavailable");
  const other = chat.open("s2");
  await pass(0);
  await other.ask({ text: "There", files: [file] });
  await pass(200);
  last().receive(0, "protocol_error", {}, "", { session_id: "s2",
    error_code: "attachment_unavailable", message: "Not now.", retryable: true });
  assert.equal(other.status.get().returned?.text, "There");
  other.tookReturned();
  assert.equal(chat.open("s1").status.get().returned?.text, "Look");
  leave();
});

test("no question is deleted while another is on its way", async () => {
  let arrive = () => {};
  const { at, leave } = await open("s1", { server: {
    uploadInlineFiles: () => new Promise((resolve) => void (arrive = () => resolve([file]))),
  } });
  const taken = at.ask({ text: "Look", files: [{ type: "file", base64: "AA==" }] });
  assert.equal(await at.deleteQuestion(keyOf(at, "Why?")), false);
  arrive();
  assert.deepEqual([await taken, texts(at).slice(0, 2)], [all, ["Why?", "So."]]);
  leave();
});

test("a wording that came back and was left again still knows its question", async () => {
  let fail = () => {};
  const { at, chat, leave } = await open("s3", { server: {
    uploadInlineFiles: () => new Promise((_, reject) => void (fail = () => reject(new Error("down")))),
  } }, { s3: detail("s3", twoVersions.map((row) => row.id === 3
    ? { ...row, metadata: { client_submission_id: "sub" } } : row)) });
  const question = keyOf(at, "Why not?");
  await at.editQuestion(question, "Look");
  await pass(200);
  refuse("attachment_unavailable");
  at.tookReturned();
  const files = [{ type: "file", base64: "AA==" }];
  const taken = at.ask({ text: "Look again", files });
  chat.open("s2");
  const back = chat.open("s3");
  await pass(0);
  assert.equal(back.status.get().returned, null);
  fail();
  assert.deepEqual(await taken, nothing);
  await pass(0);
  assert.deepEqual(back.status.get().returned,
    { text: "Look again", files, refused: null, edits: question });
  leave();
});

test("an old question of the tutor in another version is not answered by a new message", async () => {
  const { at, leave, notices } = await open("s1", {},
    { s1: detail("s1", [talk[0], withEvent(talk[1], "tool_result", asksBack)]) });
  await at.editQuestion(keyOf(at, "Why?"), "Why really?");
  await pass(200);
  named();
  at.showVersion(1);
  void at.ask({ text: "Go on" });
  await pass(200);
  assert.deepEqual([commands("submit_user_reply").length, commands("cancel_turn").length], [0, 1]);
  acknowledge("cancel_turn");
  done(2, 3, { status: "cancelled", parent_message_id: null });
  await pass(500);
  assert.deepEqual(started(), ["Why really?", "Go on"]);
  assert.equal(notices.some(({ code }) => code === "sentAsMessage"), false);
  leave();
});

test("nothing that waited is there for another account", async () => {
  // Nobody has to hear about an answer of the last one either.
  for (const isReply of [false, true]) {
    Socket.all = [];
    const { at, chat, leave, problems } = await (isReply ? waiting() : waitingVersion());
    const taken = at.ask({ text: "Mine" });
    await pass(0);
    if (!isReply) {
      chat.open("s2");
      await pass(16_000);
      assert.equal(chat.open("s1").status.get().returned?.text, "Mine");
    }
    updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: `other${isReply}` });
    await pass(200_000);
    assert.deepEqual(await taken, nothing);
    assert.equal(chat.open("s1").status.get().returned, null);
    assert.equal(problems.some(({ code }) => code === "replyUnconfirmed"), false);
    leave();
  }
});

test("words written for a conversation that was left while they waited are there again", async () => {
  const { at, chat, leave } = await waitingVersion();
  assert.deepEqual([phase(at), at.status.get().isOtherVersionRunning], ["idle", true]);
  const taken = at.ask({ text: "Go on", files: [file] });
  assert.equal(phase(at), "sending");
  chat.open("s2");
  await pass(16_000);
  assert.deepEqual(await taken, nothing);
  assert.deepEqual(chat.open("s2").status.get().returned, null);
  const back = chat.open("s1");
  assert.deepEqual(back.status.get().returned, { text: "Go on", files: [file], refused: null });
  back.tookReturned();
  assert.equal(back.status.get().returned, null);
  assert.deepEqual(started(), ["Why really?"]);
  leave();
});

test("a new wording is kept when the student goes away before it is sent", async () => {
  const { at, chat, leave, problems } = await waitingVersion();
  const key = keyOf(at, "Why?");
  const edited = at.editQuestion(key, "Why ever?");
  chat.open("s2");
  await pass(16_000);
  assert.equal(await edited, false);
  assert.deepEqual(problems, [{ code: "editNotSent", title: "Title of s1" }]);
  const back = chat.open("s1");
  assert.deepEqual(back.status.get().unsentEdit, { key, text: "Why ever?" });
  back.forgetEdit();
  assert.equal(back.status.get().unsentEdit, null);
  leave();
});

test("rewords a question, and shows the version that is asked for", async () => {
  const { at, leave } = await open();
  assert.equal(await at.editQuestion(keyOf(at, "Why?"), "Why really?"), true);
  await pass(200);
  refuse("conversation_changed");
  await pass(200);
  assert.equal(at.messages.get().at(-1)!.text, "Why really?");
  assert.equal(at.messages.get().at(-1)!.state, "unsent");
  leave();
  const { at: other } = await open("s3", { server: { updateBranchSelection: down } });
  assert.deepEqual([texts(other), other.messages.get()[0].versions?.previous],
    [["Why not?", "Hm."], 1]);
  other.showVersion(1);
  // The server only remembers the choice.
  await pass(0);
  assert.deepEqual(texts(other), ["Why?", "So."]);
});

test("a new wording that cannot go out is not taken because of what waited behind it", async () => {
  const { at, leave } = await waitingVersion();
  const edited = at.editQuestion(keyOf(at, "Why?"), "Why ever?");
  assert.equal(await at.editQuestion(keyOf(at, "Why?"), "Again"), false);
  assert.deepEqual(await at.ask({ text: "Then this" }), all);
  await pass(16_000);
  assert.equal(await edited, false);
  assert.deepEqual(at.status.get().waiting.map(({ text }) => text), ["Then this"]);
  leave();
});

test("sends an unsent question again, or drops it", async () => {
  const { at, leave } = await open();
  await at.ask({ text: "One" });
  await pass(200);
  refuse();
  const key = keyOf(at, "One");
  assert.equal(await at.sendUnsent(keyOf(at, "Why?")), false);
  assert.equal(await at.sendUnsent(key), true);
  assert.equal(at.discardUnsent(key), false);
  await pass(200);
  assert.deepEqual(started(), ["One", "One"]);
  refuse();
  assert.deepEqual([texts(at), at.messages.get().at(-1)!.state], [["Why?", "So.", "One"], "unsent"]);
  assert.equal(at.discardUnsent(key), true);
  assert.deepEqual(texts(at), ["Why?", "So."]);
  leave();
});

test("stops an answer, also one that is not on its way yet", async () => {
  const { at, leave, problems } = await open();
  await at.stop();
  await at.ask({ text: "One" });
  await at.stop();
  await pass(1_000);
  assert.deepEqual([started(), at.messages.get().at(-1)!.state], [[], "unsent"]);
  leave();
  const again = await open("s2");
  await again.at.ask({ text: "Two" });
  await pass(200);
  last().receive(1, "session", { session_id: "s2", turn_id: "t1" });
  const refused = again.at.stop();
  await pass(0);
  last().drop();
  Socket.reachable = false;
  await pass(120_000);
  await refused;
  assert.equal(again.problems.some(({ code }) => code === "unreachable"), true);
  assert.deepEqual(problems, []);
  again.leave();
});

test("a stop while files go up stops the question once it is there", async () => {
  let arrive = () => {};
  const { at, leave } = await open("s1", { server: {
    uploadInlineFiles: () => new Promise((resolve) => void (arrive = () => resolve([file]))),
  } });
  const taken = at.ask({ text: "Look", files: [{ type: "file", base64: "AA==" }] });
  const stopped = at.stop();
  await pass(0);
  assert.equal(phase(at), "sending");
  arrive();
  await pass(1_000);
  await stopped;
  assert.deepEqual([await taken, started(), at.messages.get().at(-1)!.state], [all, [], "unsent"]);
  leave();
});

test("stops only what is on screen", async () => {
  const { at, leave } = await waitingVersion();
  await at.stop();
  assert.deepEqual(commands("cancel_turn"), []);
  leave();
});

test("writes an answer again, and puts the old one back when the server refuses", async () => {
  const { at, leave, problems } = await open();
  assert.equal(at.status.get().canAnswerAgain, true);
  void at.answerAgain();
  await pass(200);
  assert.equal(commands("regenerate").length, 1);
  assert.deepEqual([phase(at), texts(at)], ["sending", ["Why?", ""]]);
  refuse("regenerate_busy");
  assert.deepEqual([phase(at), texts(at), problems], ["idle", ["Why?", "So."], [refusal]]);
  leave();
});

test("of two questions with the same key each is found by its own", async () => {
  const deleted: number[] = [];
  const metadata = { client_submission_id: "sub" };
  const { at, leave } = await open("s1", { server: { deleteMessage: async (_, id) => {
    deleted.push(id);
    return { detachedThreadIds: [], deletedMessageIds: [id] };
  } } }, { s1: detail("s1",
    [{ ...talk[0], metadata }, talk[1], { ...saved(3, "user", "Again", 2), metadata }]) });
  assert.equal(await at.deleteQuestion(keyOf(at, "Again")), true);
  assert.deepEqual(deleted, [3]);
  leave();
});

test("deletes a question, and says when the server did not", async () => {
  let isDown = true;
  const { at, leave, problems } = await open("s1", { server: { deleteMessage: async () => {
    if (isDown) throw new Error("down");
    return { detachedThreadIds: [], deletedMessageIds: [1, 2] };
  } } });
  assert.equal(await at.deleteQuestion(keyOf(at, "Why?")), false);
  assert.deepEqual([texts(at), problems], [["Why?", "So."], [{ code: "deleteFailed" }]]);
  isDown = false;
  assert.equal(await at.deleteQuestion(keyOf(at, "Why?")), true);
  assert.deepEqual(texts(at), []);
  leave();
});

test("renames, reads steps and changes settings, and stays as it was when that fails", async () => {
  const { at, leave } = await open("s1", {
    server: { updateSessionTitle: async (_, title) => {
      if (title === "Bad") throw new Error("down");
      return { title };
    } },
  });
  await assert.rejects(at.rename("Bad"));
  assert.equal(at.status.get().title, "Title of s1");
  await at.rename("Limits");
  assert.equal(at.status.get().title, "Limits");
  const model = { profile_id: "p", model_id: "m" };
  at.change({ books: ["Signals"], persona: "calm", model, webSearch: true });
  at.change({ persona: "" });
  assert.deepEqual(at.settings.get(), { books: ["Signals"], persona: "", model, webSearch: true });
  await at.ask({ text: "One" });
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([command.knowledge_bases, command.persona, command.llm_selection, command.tools],
    [["Signals"], "", model, ["reason", "web_search"]]);
  leave();
});

/** A page on which the tutor waits for an answer. */
async function waiting() {
  const at = await open();
  await at.at.ask({ text: "And then?" });
  await pass(200);
  named();
  asksTutor(2);
  return at;
}

test("takes typed words as the answer to what the tutor asks, and leaves the files", async () => {
  const { at, leave } = await waiting();
  assert.deepEqual(await at.ask({ text: " ", files: [file] }), nothing);
  const taken = at.ask({ text: "The first", files: [file] });
  // The tutor's question takes one answer.
  assert.deepEqual(await at.ask({ text: "The second" }), nothing);
  await pass(0);
  assert.deepEqual(commands("submit_user_reply").map(({ text }) => text), ["The first"]);
  acknowledge("submit_user_reply");
  assert.deepEqual(await taken, { text: true, files: false });
  assert.deepEqual(started(), ["And then?"]);
  leave();
});

test("words for a question that is over become a message, with their files", async () => {
  const { at, leave, notices } = await waiting();
  done(3);
  await pass(0);
  assert.equal(phase(at), "waitingForStudent");
  const taken = at.ask({ text: "The first", files: [file] });
  await pass(0);
  acknowledge("submit_user_reply", false);
  await pass(500);
  assert.deepEqual(await taken, all);
  assert.deepEqual(notices.filter(({ code }) => code === "sentAsMessage"),
    [{ code: "sentAsMessage" }]);
  assert.deepEqual(started(), ["And then?", "The first"]);
  leave();
});

const resolved = {
  ask_user_resolved: true, ask_user_tool_call_id: "c", reply_preview: "The first",
};
const other = { ...resolved, reply_preview: "Something else" };
/** What the server has when it says that nothing waits for the reply. */
const outcomes: Record<string, {
  arrive(): void; row?: Json[]; isRunning?: boolean; taken: Taken; sent: string[];
  problem?: "replyUnconfirmed" | "alreadyAnswered";
}> = {
  "has it, and the page knows": { arrive: () => last().receive(3, "progress", resolved),
    taken: { text: true, files: false }, sent: [] },
  "has it, and an answer to the next question": { arrive: () => {
    last().receive(3, "progress", resolved);
    last().receive(4, "progress", { ...other, ask_user_tool_call_id: "d" });
  }, taken: { text: true, files: false }, sent: [] },
  "has it, and only the saved answer tells": { arrive: () => {}, row: [resolved],
    taken: { text: true, files: false }, sent: [] },
  "does not have it, as the saved answer tells": { arrive: () => {}, row: [], taken: all,
    sent: ["The first"] },
  "has nothing of that turn": { arrive: () => {}, taken: all, sent: ["The first"] },
  "is still at that turn": { arrive: () => {}, isRunning: true, taken: nothing, sent: [],
    problem: "replyUnconfirmed" },
  "has another one, and the page knows": { arrive: () => last().receive(3, "progress", other),
    taken: nothing, sent: [], problem: "alreadyAnswered" },
  "has another one, and only the saved answer tells": { arrive: () => {}, row: [other],
    taken: nothing, sent: [], problem: "alreadyAnswered" },
};
for (const [name, { arrive, row, isRunning, taken, sent, problem }] of Object.entries(outcomes)) {
  test(`a reply that is repeated after a lost connection, when the server ${name}`, async () => {
    const { at, leave, problems, rows } = await waiting();
    const answered = at.ask({ text: "The first", files: [file] });
    await pass(0);
    last().drop();
    await pass(1_000);
    const [reply, again] = commands("submit_user_reply");
    assert.equal(again.command_id, reply.command_id);
    if (row) {
      const answer = withEvent(saved(4, "assistant", "", 3), "tool_result", asksBack);
      const [asked] = answer.events!.map((event) => ({ ...event, turn_id: "t1" }));
      answer.events = [asked, ...row.map((metadata) =>
        ({ ...asked, type: "progress" as const, metadata }))];
      rows.s1 = detail("s1", [...talk, saved(3, "user", "And then?", 2), answer]);
    }
    if (isRunning) rows.s1 = { ...rows.s1, active_turns: [{ id: "t1" }] } as SessionDetail;
    arrive();
    acknowledge("submit_user_reply", false);
    await pass(500);
    assert.deepEqual(await answered, taken);
    if (sent.length) done(3);
    await pass(500);
    assert.deepEqual(started(), ["And then?", ...sent]);
    assert.deepEqual(problems, problem ? [{ code: problem }] : []);
    leave();
  });
}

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

/** The saved conversation, in which the question of the tutor has this answer. */
function answeredWith(metadata: Json) {
  const answer = withEvent(saved(4, "assistant", "", 3), "tool_result", asksBack);
  const [asked] = answer.events!.map((event) => ({ ...event, turn_id: "t1" }));
  answer.events = [asked, { ...asked, type: "progress" as const, metadata }];
  return detail("s1", [...talk, saved(3, "user", "And then?", 2), answer]);
}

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

test("answers and skips practice, one turn at a time", async () => {
  const group = { question_id: "g", prompt: "Two of them", question_type: "group", questions: [
    { question_id: "a", prompt: "1 + 1?" }, { question_id: "b", prompt: "2 + 2?" },
  ] };
  const { at, leave, problems } = await open("s1", {}, { s1: detail("s1", [
    talk[0], withEvent(talk[1], "tool_result", { tool_metadata: { mastery_question: group } }),
  ], learning()) });
  assert.equal(await at.answerPractice("q", " "), false);
  assert.equal(await at.answerPractice("g", [{ questionId: "b", text: "4" }]), true);
  assert.equal(await at.skipPractice("g", "Skip it"), false);
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([command.content, command.mastery_answer, command.tools, command.capability],
    ["2. 4", { question_id: "g", text: "2. 4", answers: { b: "4" } }, null, "tm_mastery"]);
  refuse();
  assert.deepEqual([problems, phase(at)], [[refusal], "idle"]);
  leave();
});

test("skips a practice question in the student's words", async () => {
  const { at, leave } = await open("s1", {}, { s1: detail("s1", talk, learning()) });
  assert.equal(await at.skipPractice("q", "Skip it"), true);
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([command.content, command.mastery_skip], ["Skip it", { question_id: "q" }]);
  leave();
});

test("changes the learning mode with the newest course path, once the server agrees", async () => {
  const asked: string[][] = [];
  let failure: Error | null = null;
  const { at, leave, problems, rows } = await open("s1", { turnSettings: {
    changeLearningMode: async (...request) => {
      asked.push(request);
      if (failure) throw failure;
      return request[2];
    },
  } }, { s1: detail("s1", talk, learning()) });
  rows.s1 = detail("s1", talk, learning({ mastery_path_id: "moved" }));
  const now = () => at.status.get().learning;
  failure = new ApiError(
    { code: "http", message: "No outline yet.", retryable: false, scope: "network", status: 409 });
  assert.equal(await at.switchLearningMode("review"), false);
  for (failure of [new TypeError("down"), new ApiError(
    { code: "http", message: "Broken.", retryable: true, scope: "network", status: 503 })]) {
    assert.equal(await at.switchLearningMode("review"), false);
  }
  assert.deepEqual(problems, [{ code: "refused", message: "No outline yet." },
    ...Array(2).fill({ code: "learningModeNotChanged" })]);
  assert.deepEqual(now(), { mode: "study", pathId: "p" });
  failure = null;
  assert.equal(await at.switchLearningMode("review"), true);
  assert.deepEqual([asked.at(-1), now()],
    [["moved", "s1", "review"], { mode: "review", pathId: "moved" }]);
  await at.ask({ text: "One" });
  assert.equal(await at.switchLearningMode("study"), false);
  assert.equal(asked.length, 4);
  leave();
});

test("changes the learning mode only here while there is no course path", async () => {
  const { at, chat, leave } = await open();
  assert.equal(await at.switchLearningMode("study"), false);
  const fresh = chat.start({ mode: "learning", begin: "outline" });
  assert.equal(await fresh.switchLearningMode("study"), true);
  await fresh.ask({ text: "One" });
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([command.capability, command.mastery_session_mode], ["tm_mastery", "study"]);
  leave();
});

test("a question asked while the learning mode changes goes to the new one", async () => {
  let agree = (_: "review") => {};
  const { at, chat, leave } = await open("s1", { turnSettings: {
    changeLearningMode: () => new Promise((resolve) => void (agree = resolve)),
  } }, { s1: detail("s1", talk, learning()) });
  const changed = at.switchLearningMode("review");
  const taken = [at.ask({ text: "One" }), at.ask({ text: "Two" })];
  await pass(0);
  assert.deepEqual([phase(at), started()], ["sending", []]);
  agree("review");
  assert.deepEqual([await changed, ...await Promise.all(taken)], [true, all, all]);
  await pass(200);
  assert.deepEqual(started(), ["One"]);
  assert.equal(commands("start_turn")[0].mastery_session_mode, "review");
  at.takeBack(at.status.get().waiting[0].id);
  done(1);
  // What the server has agreed to also counts for a student who is gone.
  const again = at.switchLearningMode("study");
  await pass(0);
  chat.open("s2");
  agree("review");
  await pass(0);
  assert.equal(await again, true);
  leave();
});

test("begins a research from its outline, as it was asked for", async () => {
  const { at, leave, problems } = await open("s1", {}, outline());
  const [question, { key }] = at.messages.get();
  assert.equal(await at.startResearch(question.key, poles), false);
  assert.equal(await at.startResearch(key, [{ title: " ", overview: "" }]), false);
  assert.equal(await at.startResearch(key, poles), true);
  await pass(200);
  const [command] = commands("start_turn");
  assert.deepEqual([
    command.content, command.capability, command.config, command.persist_user_message, command.tools,
    command.knowledge_bases, command.persona, command.history_references,
    (command.attachments as Json[]).map(({ id }) => id),
  ], [
    "Filters", "deep_research",
    { depth: "deep", confirmed_outline: [{ title: "Zeros", overview: "Where" }] }, false,
    ["paper_search"], ["Signals"], "calm", ["s7"], ["f1"],
  ]);
  assert.equal(at.messages.get().length, 2);
  assert.equal(await at.startResearch(key, poles), false);
  refuse();
  const state = () => at.messages.get()[1].parts.flatMap(
    (part) => part.kind === "research" ? [part.state] : []);
  assert.deepEqual(problems, [refusal]);
  assert.notDeepEqual(state(), ["researching"]);
  assert.equal(await at.startResearch(key, poles), true);
  await pass(200);
  named();
  last().receive(2, "result", {
    response: "# Filters\n\n## 1. A\n\na\n\n## 2. B\n\nb\n\n## 3. C\n\nc.",
  });
  done(3, 2);
  assert.deepEqual([state(), phase(at)], [["done"], "idle"]);
  assert.equal(await at.startResearch(key, poles), false);
  leave();
});

test("reads all the steps behind an answer, and goes back to the few", async () => {
  const step = (seq: number) => ({ type: "thinking", source: "chat", stage: "thinking", content: `${seq}`,
    seq, timestamp: 1, session_id: "s1", turn_id: "t0", metadata: { call_id: `${seq}` } });
  const { at, leave } = await open("s1", { server: { getMessageTrace: async () => ({
    events: [step(1), step(2)], session_id: "s1", message_id: 2, turn_id: "t0", total: 2,
    last_seq: 2, next_seq: null, complete: true,
  }) as MessageTracePage } }, { s1: detail("s1", [talk[0], {
    ...talk[1], events: [step(1)], trace: { turn_id: "t0", truncated: true, total: 2 },
  } as unknown as SessionMessage]) });
  const count = () => at.messages.get()[1].parts
    .flatMap((part) => part.kind === "steps" ? part.events : []).length;
  const { key } = at.messages.get()[1];
  assert.equal(count(), 1);
  await at.showSteps(key);
  assert.equal(count(), 2);
  at.hideSteps(key);
  assert.ok(count() < 2);
  leave();
});

test("a plain question below an old research goes to the tutor", async () => {
  const rows = outline();
  rows.s1.preferences = { capability: "deep_research" };
  const { at, leave } = await open("s1", {}, rows);
  await at.ask({ text: "And poles?" });
  await pass(200);
  assert.equal(commands("start_turn")[0].capability, null);
  leave();
});
