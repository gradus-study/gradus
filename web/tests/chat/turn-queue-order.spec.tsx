// MIT-licensed project file (not derived from DeepTutor sources).
// Waiting messages run in order across uploads, disconnects, failures and refusals.
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Socket, Upload, admit, asked, chat, cleanupTurnOrder, comeBack, done, giveUp, inlinePhoto, lastStarted, observeAnswering, open, pass, saved, send, setupTurnOrder, shown, step, uploaded } from "./helpers/turn-order";

const NOW = Date.UTC(2026, 11, 27, 3, 4, 5) / 1000;
let answering: boolean[] = [];
beforeEach(() => {
  answering = [];
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW * 1000);
  observeAnswering(() => answering);
  setupTurnOrder();
});
afterEach(cleanupTurnOrder);

it("sends a waiting message over a connection that outlives the turn before it", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => first.receive(done("t1", 1, null)));
  await pass(1_000);

  expect(lastStarted().command).toMatchObject({ content: "Two", parent_message_id: 2 });
  // The connection of a finished turn is closed only after a while.
  await pass(20_000);
  const second = await admit("t2", "Answer two");
  await step(() => second.receive(done("t2", 3, 2)));

  expect(chat.state.isStreaming).toBe(false);
  expect(chat.state.messages.map((message) => message.content)).toEqual([
    "One", "Answer one", "Two", "Answer two",
  ]);
});

it("sends waiting messages one turn at a time", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => chat.queueMessage("Three", ["Three"], false));
  await step(() => first.receive(done("t1", 1, null)));
  await pass(1_000);
  expect(asked()).toEqual(["One", "Two"]);
  expect(chat.state.queuedMessages.map((message) => message.content)).toEqual(["Three"]);

  const second = await admit("t2", "Answer two");
  await step(() => second.receive(done("t2", 3, 2)));
  await pass(1_000);
  expect(asked()).toEqual(["One", "Two", "Three"]);
});

it("sends waiting messages one turn at a time when their files still have to be uploaded", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two", [inlinePhoto()]], false));
  await step(() => chat.queueMessage("Three", ["Three", [inlinePhoto()]], false));
  await step(() => first.receive(done("t1", 1, null)));
  expect(Upload.all).toHaveLength(1);
  await uploaded(0);
  await pass(1_000);
  expect(asked()).toEqual(["One", "Two"]);

  const second = await admit("t2", "Answer two");
  await step(() => second.receive(done("t2", 3, 2)));
  await uploaded(1);
  await pass(1_000);
  expect(lastStarted().command).toMatchObject({ content: "Three", parent_message_id: 4 });
});

it("lets the page see a turn end when a waiting message follows at once", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  answering = [];
  await step(() => first.receive(done("t1", 1, null)));

  expect(answering).toEqual([false, true]);
});

it("sends an unsent message again before the one waiting behind it", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => chat.queueMessage("Three", ["Three"], false));
  Socket.reachable = false;
  await step(() => first.receive(done("t1", 1, null)));
  await giveUp();
  const unsent = chat.state.messages.at(-1)!;
  expect(unsent).toMatchObject({ content: "Two", failedSubmission: true });
  await comeBack();
  await step(() => void chat.retryFailedSubmission(unsent.id!));
  await pass(10_000);

  expect(asked()).toEqual(["One", "Two"]);
  expect(chat.state.queuedMessages.map((message) => message.content)).toEqual(["Three"]);
});

it.each(["running", "waiting_input"])(
  "asks once for the events of a turn that is %s when its conversation is opened",
  async (status) => {
    await open({
      status,
      updated_at: NOW,
      active_turns: [{ id: "t1", turn_id: "t1" }],
      messages: [saved(1, "user", "One", null)],
    });
    await pass(1_000);

    const replays = Socket.all
      .flatMap((socket) => socket.commands)
      .filter(({ type }) => type === "subscribe_turn" || type === "resume_from");
    expect(replays).toHaveLength(1);
    expect(replays[0]).toMatchObject({ turn_id: "t1" });
  },
);

it("never shows a message as unsent while its refused files send it back", async () => {
  await open();
  await send("One");
  await step(() =>
    lastStarted().socket.receive({
      type: "protocol_error", error_code: "attachment_unavailable", message: "", retryable: false,
      metadata: { attachments: [] },
    }),
  );

  expect(shown.at(-1)).toEqual({ failed: false, questions: 0, returned: "One" });
  expect(shown.filter(({ failed }) => failed)).toEqual([]);
});
