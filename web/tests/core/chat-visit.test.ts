// MIT-licensed project file (not derived from DeepTutor sources).
// A whole visit with nothing but `createChat`: no framework, and none of the parts behind it. It
// shows that this one entry is enough for an interface.
import assert from "node:assert/strict";
import { test } from "node:test";

import { createChat } from "../../core/turn/chat";
import { detail, talk } from "./chat-page";
import { last, pass, standInBrowser, type Json } from "./stand-ins";

standInBrowser();

test("a visit from opening a conversation to coming back after a lost connection", async () => {
  const problems: string[] = [];
  const chat = createChat({
    server: {
      getSession: async (id) => detail(id, talk),
      updateBranchSelection: async () => {},
      getMessageTrace: () => Promise.reject(new Error("not asked for")),
      replaceSubmission: () => Promise.reject(new Error("not asked for")),
      supportsSubmissionReplacement: async () => false,
      uploadInlineFiles: async (files) => files,
      updateSessionTitle: async (_, title) => ({ title }),
      deleteMessage: () => Promise.reject(new Error("not asked for")),
    },
    turnSettings: {
      readStudentTools: async () => ({ enabled: [], canSearchWeb: false }),
      changeLearningMode: async (_path, _id, mode) => mode,
    },
    language: () => "en",
    onProblem: ({ code }) => void problems.push(code),
    onNotice: () => {},
  });
  const leave = chat.begin();

  // What a page would draw.
  const at = chat.open("s1");
  let shown: string[] = [];
  let phase = "";
  at.messages.subscribe(() => void (shown = at.messages.get().map(({ text }) => text)));
  at.status.subscribe(() => void (phase = at.status.get().phase));
  // What the server would answer.
  const receive = (turn_id: string, seq: number, type: string, metadata: Json = {}, text = "") =>
    last().receive(seq, type, metadata, text, { turn_id });
  const answer = (turn: string, text: string, question: number, parent: number | null) => {
    receive(turn, 1, "session");
    receive(turn, 2, "content", {}, text);
    receive(turn, 3, "done", {
      status: "completed", user_message_id: question, assistant_message_id: question + 1,
      parent_message_id: parent,
    });
  };

  // Open.
  await pass(0);
  assert.deepEqual([phase, shown], ["idle", ["Why?", "So."]]);

  // Ask, and ask something else meanwhile: it waits, and is asked after the answer.
  assert.equal((await at.ask({ text: "And poles?" })).text, true);
  await at.ask({ text: "And zeros?" });
  assert.deepEqual(at.status.get().waiting.map(({ text }) => text), ["And zeros?"]);
  await pass(500);
  answer("t1", "They ring.", 3, 2);
  assert.deepEqual(shown.slice(0, 4), ["Why?", "So.", "And poles?", "They ring."]);
  await pass(500);
  assert.deepEqual([shown.at(-2), at.status.get().waiting], ["And zeros?", []]);

  // Stop.
  receive("t2", 1, "session");
  receive("t2", 2, "content", {}, "They no");
  assert.equal(phase, "answering");
  const stopped = at.stop();
  await pass(0);
  const { command_id } = last().commands.find(({ type }) => type === "cancel_turn")!;
  last().receive(0, "command_ack", {}, "",
    { command_type: "cancel_turn", command_id, accepted: true, turn_id: "t2" });
  await stopped;
  receive("t2", 3, "done", {
    status: "cancelled", user_message_id: 5, assistant_message_id: 6, parent_message_id: 4,
  });
  assert.deepEqual([phase, shown.at(-1)], ["idle", "They no"]);

  // Another wording of the first question, and back to the one before.
  const [first] = at.messages.get();
  assert.equal(await at.editQuestion(first.key, "Why not?"), true);
  await pass(500);
  answer("t3", "Because.", 7, null);
  assert.deepEqual(shown, ["Why not?", "Because."]);
  const { previous, index, total } = at.messages.get()[0].versions!;
  assert.deepEqual([index, total], [2, 2]);
  at.showVersion(previous!);
  assert.deepEqual(shown.slice(0, 2), ["Why?", "So."]);

  // The connection is lost in the middle of an answer, and the rest of it arrives all the same.
  await at.ask({ text: "Once more?" });
  await pass(500);
  receive("t4", 1, "session");
  receive("t4", 2, "content", {}, "One ");
  const lost = last();
  lost.drop();
  await pass(1_000);
  assert.deepEqual([last() === lost, phase], [false, "answering"]);
  const [resumed] = last().commands;
  assert.deepEqual([resumed.type, resumed.turn_id], ["resume_from", "t4"]);
  receive("t4", 3, "content", {}, "thing.");
  receive("t4", 4, "done", {
    status: "completed", user_message_id: 9, assistant_message_id: 10, parent_message_id: 6,
  });
  assert.deepEqual([phase, shown.slice(-2)], ["idle", ["Once more?", "One thing."]]);

  assert.deepEqual([at.status.get().endedTurns, [...chat.answering.get()], problems], [4, [], []]);
  leave();
});
