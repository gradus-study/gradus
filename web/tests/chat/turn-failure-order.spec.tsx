// MIT-licensed project file (not derived from DeepTutor sources).
// Sending and retrying after a failed answer preserves event and connection ownership.
import { Socket } from "./helpers/turn-order";

import { observeSequence } from "./helpers/turn-order";

import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { admit, asked, chat, cleanupTurnOrder, confirmStop, event, failed, lastStarted, open, pass, saved, send, server, setupTurnOrder, step } from "./helpers/turn-order";

vi.mock("@/lib/notifications", () => ({ notify: vi.fn() }));
let seq = 0;
beforeEach(() => {
  observeSequence(() => seq, value => { seq = value; });
  setupTurnOrder();
});
afterEach(cleanupTurnOrder);

/** A conversation whose last answer has failed, but whose turn the server has not ended yet. */
async function failedButNotOver() {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Later", ["Later"], false));
  await step(() => first.receive(failed("t1")));
  server.session = {
    id: "s1", session_id: "s1", status: "failed", preferences: {},
    messages: [{
      ...saved(1, "user", "One", null),
      metadata: { client_submission_id: lastStarted().command.client_submission_id },
    }],
  };
  const over = event("t1", "done", {
    status: "failed", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
  });
  return { first, end: () => step(() => first.receive(over)) };
}
const retries = () =>
  Socket.all.flatMap((socket) =>
    socket.commands.filter(({ type }) => type === "regenerate").map(() => socket));

it("does not lose a retry when the failed turn ends while the server is asked about it", async () => {
  const { end } = await failedButNotOver();
  let answer = () => {};
  server.read = new Promise((resolve) => void (answer = resolve));
  await step(() => void chat.resendLastMessage());
  await end();
  await pass(1_000);
  expect(asked()).toEqual(["One"]);
  await step(() => answer());
  await pass(1_000);

  expect(retries()).toHaveLength(1);
  expect(asked()).toEqual(["One"]);
});

it("sends a waiting message when the server cannot be asked about a retry", async () => {
  const { end } = await failedButNotOver();
  let refuse = (_: Error) => {};
  server.read = new Promise((_, reject) => void (refuse = reject));
  await step(() => void chat.resendLastMessage());
  await end();
  await step(() => refuse(new Error("offline")));
  await pass(1_000);

  expect(retries()).toEqual([]);
  expect(asked()).toEqual(["One", "Later"]);
});

it.each([false, true])(
  "answers a stopped question again though its turn ends meanwhile (a message waiting: %s)",
  async (waiting) => {
    await open();
    await send("One");
    const first = await admit("t1", "Answer one");
    if (waiting) await step(() => chat.queueMessage("Later", ["Later"], false));
    await step(() => void chat.cancelStreamingTurn());
    await confirmStop(first);
    server.session = {
      id: "s1", session_id: "s1", status: "cancelled", preferences: {},
      messages: [{
        ...saved(1, "user", "One", null),
        metadata: { client_submission_id: lastStarted().command.client_submission_id },
      }],
    };
    let answer = () => {};
    server.read = new Promise((resolve) => void (answer = resolve));
    await step(() => void chat.regenerateLastMessage());
    await step(() =>
      first.receive(event("t1", "done", {
        status: "cancelled", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
      })),
    );
    await step(() => answer());
    await pass(1_000);

    expect(retries()).toHaveLength(1);
    const [socket] = retries();
    expect(socket.commands.find(({ type }) => type === "regenerate"))
      .toMatchObject({ message_id: 2, newest_seen_message_id: 2 });
    expect(chat.state.messages.map(({ content, parentMessageId }) => [content, parentMessageId]))
      .toEqual([["One", null], ["", 1]]);
    seq = 0;
    await step(() => {
      socket.receive(event("t2", "session", { session_id: "s1", turn_id: "t2" }));
      socket.receive(event("t2", "content", {}, "Better answer"));
      socket.receive(event("t2", "done", {
        status: "completed", user_message_id: 1, assistant_message_id: 3, parent_message_id: null,
      }));
    });
    await pass(1_000);

    expect(chat.state.messages.slice(0, 2).map(({ id, content }) => [id, content])).toEqual([
      [1, "One"], [3, "Better answer"],
    ]);
    expect(asked()).toEqual(waiting ? ["One", "Later"] : ["One"]);
    if (waiting) expect(lastStarted().command).toMatchObject({ parent_message_id: 3 });
  },
);

it.each([
  ["cannot be read", null],
  ["does not have the question yet", []],
  ["names it by a string", [{ ...saved(1, "user", "B", null), id: "1" }]],
])("answers a card's answer again though its turn ends while the server %s", async (_, messages) => {
  await open();
  await send("B", undefined, undefined, undefined, { masteryAnswer: { question_id: "q", text: "B" } });
  expect(lastStarted().command.client_submission_id).toBeUndefined();
  const first = await admit("t1", "Right");
  await step(() => void chat.cancelStreamingTurn());
  await confirmStop(first);
  server.session = { id: "s1", session_id: "s1", status: "cancelled", preferences: {}, messages };
  let answer = () => {};
  server.read = new Promise((resolve, reject) => {
    answer = () => (messages ? resolve() : reject(new Error("offline")));
  });
  await step(() => void chat.regenerateLastMessage());
  await step(() =>
    first.receive(event("t1", "done", {
      status: "cancelled", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
    })),
  );
  await step(() => answer());
  await pass(1_000);

  expect(retries()).toHaveLength(1);
  expect(retries()[0].commands.find(({ type }) => type === "regenerate"))
    .toMatchObject({ message_id: 2 });
});

it("does not answer a turn of another page again when it appears while the server is asked", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => void chat.cancelStreamingTurn());
  await confirmStop(first);
  let answer = () => {};
  server.read = new Promise((resolve) => void (answer = resolve));
  await step(() => void chat.regenerateLastMessage());
  server.read = Promise.resolve();
  server.session = {
    id: "s1", session_id: "s1", status: "completed", preferences: {},
    messages: [
      {
        ...saved(1, "user", "One", null),
        metadata: { client_submission_id: lastStarted().command.client_submission_id },
      },
      saved(2, "assistant", "Answer one", 1),
      saved(3, "user", "Elsewhere", 2), saved(4, "assistant", "Answer elsewhere", 3),
    ],
  };
  await step(() => chat.loadSession("s1", { revalidate: true }));
  await step(() => answer());
  await pass(1_000);

  expect(retries()).toEqual([]);
  expect(chat.state.isStreaming).toBe(false);
  expect(chat.state.messages.map(({ content }) => content)).toEqual([
    "One", "Answer one", "Elsewhere", "Answer elsewhere",
  ]);
});
