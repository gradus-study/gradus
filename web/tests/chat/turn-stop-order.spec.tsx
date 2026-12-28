// MIT-licensed project file (not derived from DeepTutor sources).
// Late stop acknowledgements and terminal events leave subsequent turns and sessions intact.
import { observeSequence } from "./helpers/turn-order";

import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { Socket, admit, asked, chat, cleanupTurnOrder, comeBack, confirmStop, done, event, failedButNotOver, failed, giveUp, lastStarted, open, pass, retries, saved, send, server, setupTurnOrder, step } from "./helpers/turn-order";

const NOW = Date.UTC(2026, 11, 27, 3, 4, 5) / 1000;
let seq = 0;
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW * 1000);
  observeSequence(() => seq, value => { seq = value; });
  setupTurnOrder();
});
afterEach(cleanupTurnOrder);

it.each([0, 10, 1_000])(
  "leaves the next turn alone when the stop of the one before is confirmed %i ms after its end",
  async (delay) => {
    await open();
    await send("One");
    const first = await admit("t1", "Answer one");
    await step(() => chat.queueMessage("Two", ["Two"], false));
    await step(() => chat.queueMessage("Three", ["Three"], false));
    await step(() => void chat.cancelStreamingTurn());
    await step(() => first.receive(done("t1", 1, null)));
    await pass(delay);
    await confirmStop(first);
    await pass(1_000);

    expect(asked()).toEqual(["One", "Two"]);
    const second = await admit("t2", "Answer two");
    expect(chat.state.isStreaming).toBe(true);
    await step(() => second.receive(done("t2", 3, 2)));
    await pass(1_000);
    expect(asked()).toEqual(["One", "Two", "Three"]);
    expect(chat.state.messages.map((message) => message.content)).toEqual([
      "One", "Answer one", "Two", "Answer two", "Three", "",
    ]);
  },
);

it("does not show the next turn as stopped when it is over before the stop is confirmed", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => void chat.cancelStreamingTurn());
  await step(() => first.receive(done("t1", 1, null)));
  await pass(1_000);
  const second = await admit("t2", "Answer two");
  await step(() => second.receive(done("t2", 3, 2)));
  await confirmStop(first);

  expect(chat.state.messages.at(-1)).toMatchObject({ id: 4, content: "Answer two" });
  expect(chat.state.messages.at(-1)?.events?.filter(({ type }) => type === "error")).toEqual([]);
});

it.each(["completed", undefined])(
  "keeps the streamed answer without re-reading when DONE status is %s and ids settle",
  async (status) => {
    await open();
    await send("One");
    const first = await admit("t1", "Streamed answer");
    const fetches = vi.spyOn(globalThis, "fetch");

    await step(() => first.receive(event("t1", "done", {
      status, user_message_id: 1, assistant_message_id: 2,
    })));
    await pass(0);

    expect(fetches.mock.calls.filter(([url]) => /\/sessions\/s1(\?|$)/.test(String(url))))
      .toHaveLength(0);
    expect(chat.state.messages.at(-1)).toMatchObject({ id: 2, content: "Streamed answer" });
    expect(chat.state.isStreaming).toBe(false);
  },
);

it.each([null, "not-an-id"])(
  "keeps the partial answer without re-reading when a stopped DONE has assistant id %s",
  async (assistantMessageId) => {
    await open();
    await send("One");
    const first = await admit("t1", "Partial answer");
    const fetches = vi.spyOn(globalThis, "fetch");

    await step(() => first.receive(event("t1", "done", {
      status: "cancelled", user_message_id: 1, assistant_message_id: assistantMessageId,
    })));
    await pass(0);

    expect(fetches.mock.calls.filter(([url]) => /\/sessions\/s1(\?|$)/.test(String(url))))
      .toHaveLength(0);
    expect(chat.state.messages.at(-1)?.content).toBe("Partial answer");
  },
);

it("uses the saved assistant message after a stopped turn is reconciled", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Partial answer");
  server.session = {
    id: "s1", session_id: "s1", status: "cancelled", preferences: {},
    messages: [
      saved(1, "user", "One", null),
      saved(2, "assistant", "Stored answer", 1),
    ],
  };

  await step(() => first.receive(event("t1", "done", {
    status: "cancelled", user_message_id: 1, assistant_message_id: 2,
  })));
  await pass(0);

  expect(chat.state.messages.at(-1)).toMatchObject({
    id: 2, content: "Stored answer",
  });
});

it.each(["cancelled", "failed"])(
  "uses the stored answer when the stop is confirmed before DONE (%s)",
  async (status) => {
    await open();
    await send("One");
    const first = await admit("t1", "Partial answer");
    server.session = {
      id: "s1", session_id: "s1", status, preferences: {},
      messages: [
        saved(1, "user", "One", null),
        saved(2, "assistant", "Stored answer", 1),
      ],
    };

    await step(() => void chat.cancelStreamingTurn());
    await confirmStop(first);
    await step(() => first.receive(event("t1", "done", {
      status, user_message_id: 1, assistant_message_id: 2,
    })));
    await pass(0);

    expect(chat.state.messages.at(-1)).toMatchObject({
      id: 2, content: "Stored answer",
    });
  },
);

it("updates the stopped answer without changing a turn started before its late DONE", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Partial answer");
  await step(() => void chat.cancelStreamingTurn());
  await confirmStop(first);

  await send("Two");
  await admit("t2", "New streamed answer");
  server.session = {
    id: "s1", session_id: "s1", status: "running", preferences: {},
    messages: [
      saved(1, "user", "One", null),
      saved(2, "assistant", "Stored answer", 1),
      saved(3, "user", "Two", 2),
    ],
  };

  await step(() => first.receive(event("t1", "done", {
    status: "cancelled", user_message_id: 1, assistant_message_id: 2,
  })));
  await pass(0);

  expect(chat.state.messages.map(({ id, content }) => [id, content])).toEqual([
    [1, "One"],
    [2, "Stored answer"],
    [expect.any(Number), "Two"],
    [expect.any(Number), "New streamed answer"],
  ]);
  expect(chat.state.isStreaming).toBe(true);
});

it("uses the saved assistant message when a stop ends as a failure before it is confirmed", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Partial answer");
  server.session = {
    id: "s1", session_id: "s1", status: "failed", preferences: {},
    messages: [
      saved(1, "user", "One", null),
      saved(2, "assistant", "Stored answer", 1),
    ],
  };

  await step(() => void chat.cancelStreamingTurn());
  // The server shut down while stopping: the turn ends as failed, with what it stored.
  await step(() => first.receive(event("t1", "done", {
    status: "failed", user_message_id: 1, assistant_message_id: 2,
  })));
  await confirmStop(first);
  await pass(0);

  expect(chat.state.messages.at(-1)).toMatchObject({
    id: 2, content: "Stored answer",
  });
});

it("reconciles an assistant message saved after the stopped turn ended", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Partial answer");
  const fetches = vi.spyOn(globalThis, "fetch");
  await step(() => first.receive(event("t1", "done", {
    status: "cancelled",
    user_message_id: 1,
    assistant_message_pending: true,
  })));
  await step(() => first.receive(event("t1", "session_meta", {
    assistant_message_id: null,
  })));
  await pass(0);

  expect(fetches.mock.calls.filter(([url]) => /\/sessions\/s1(\?|$)/.test(String(url))))
    .toHaveLength(0);
  expect(chat.state.messages.at(-1)?.content).toBe("Partial answer");

  server.session = {
    id: "s1", session_id: "s1", status: "cancelled", preferences: {},
    messages: [
      saved(1, "user", "One", null),
      saved(2, "assistant", "Stored answer", 1),
    ],
  };

  await step(() => first.receive(event("t1", "session_meta", {
    assistant_message_id: 2,
  })));
  await pass(0);

  expect(chat.state.messages.at(-1)).toMatchObject({
    id: 2, content: "Stored answer",
  });
});

it("leaves a turn of another page alone when the stop of the one before is confirmed late", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => void chat.cancelStreamingTurn());
  await step(() => first.receive(done("t1", 1, null)));
  server.session = {
    id: "s1", session_id: "s1", title: "", preferences: {},
    status: "running",
    updated_at: NOW,
    active_turns: [{ id: "t2", turn_id: "t2" }],
    messages: [
      saved(1, "user", "One", null), saved(2, "assistant", "Answer one", 1),
      saved(3, "user", "Two", 2),
    ],
  };
  await step(() => chat.loadSession("s1"));
  expect(chat.state.isStreaming).toBe(true);
  await confirmStop(first);

  expect(chat.state.isStreaming).toBe(true);
});

it.each([false, true])(
  "sends a waiting message only once a failed turn is over (stop asked for: %s)",
  async (stopped) => {
    await open();
    await send("One");
    const first = await admit("t1", "Answer one");
    await step(() => chat.queueMessage("Two", ["Two"], false));
    if (stopped) await step(() => void chat.cancelStreamingTurn());
    await step(() => first.receive(failed("t1", stopped ? "cancelled" : "failed")));
    if (stopped) await confirmStop(first);
    await pass(1_000);
    expect(asked()).toEqual(["One"]);

    await step(() =>
      first.receive(event("t1", "done", {
        status: stopped ? "cancelled" : "failed",
        user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
      })),
    );
    await pass(1_000);
    expect(asked()).toEqual(["One", "Two"]);
    expect(lastStarted().command).toMatchObject({ parent_message_id: 2 });
    const replays = Socket.all.flatMap((socket) => socket.commands)
      .filter(({ type }) => type === "resume_from");
    expect(replays).toEqual([]);
    await admit("t2", "Answer two");
    expect(chat.state.messages.map(({ id, content }) => [id, content])).toEqual([
      [1, "One"], [2, "Answer one"],
      [expect.any(Number), "Two"], [expect.any(Number), "Answer two"],
    ]);
  },
);

it("sends a waiting message only when the server is done with a stopped turn", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => void chat.cancelStreamingTurn());
  await confirmStop(first);
  expect(chat.state.isStreaming).toBe(false);
  expect(chat.state.messages.at(-1)?.events?.at(-1)?.metadata).toMatchObject({
    status: "cancelled",
  });
  // Until then the server refuses any other turn.
  await pass(2_000);
  expect(asked()).toEqual(["One"]);

  await step(() => {
    first.receive(failed("t1", "cancelled"));
    first.receive(event("t1", "done", {
      status: "cancelled", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
    }));
  });
  await pass(1_000);
  expect(asked()).toEqual(["One", "Two"]);
  expect(lastStarted().command).toMatchObject({ parent_message_id: 2 });
  await admit("t2", "Answer two");
  expect(chat.state.submissionFailed).toBe(false);
  expect(chat.state.messages.map(({ content }) => content)).toEqual([
    "One", "Answer one", "Two", "Answer two",
  ]);
});

it("sends a waiting message when the connection is lost while a turn is being stopped", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => void chat.cancelStreamingTurn());
  await confirmStop(first);
  await step(() => first.drop());
  await pass(1_000);

  expect(asked()).toEqual(["One", "Two"]);
});

it("sends what the student writes after a stop without waiting for the server", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => void chat.cancelStreamingTurn());
  await confirmStop(first);
  await send("Two");

  expect(asked()).toEqual(["One", "Two"]);
});

it.each([true, false])(
  "sends a waiting message after a stopped turn that never reports its end (failure shown: %s)",
  async (reported) => {
    await open();
    await send("One");
    const first = await admit("t1", "Answer one");
    await step(() => chat.queueMessage("Two", ["Two"], false));
    await step(() => void chat.cancelStreamingTurn());
    if (reported) await step(() => first.receive(failed("t1", "cancelled")));
    await confirmStop(first);
    await pass(10_000);
    expect(asked()).toEqual(["One"]);
    await pass(10_000);

    expect(asked()).toEqual(["One", "Two"]);
  },
);

it("sends a waiting message when the connection is lost before a failed turn is over", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => first.receive(failed("t1")));
  expect(asked()).toEqual(["One"]);
  await step(() => first.drop());
  await pass(1_000);

  expect(asked()).toEqual(["One", "Two"]);
  // The end of the failed turn still arrives, over its own connection.
  const again = Socket.all.find((socket) =>
    socket.commands.some(({ type, turn_id }) => type === "resume_from" && turn_id === "t1"))!;
  expect(again).not.toBe(lastStarted().socket);
  await step(() =>
    again.receive(event("t1", "done", {
      status: "failed", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
    })),
  );
  await admit("t2", "Answer two");
  expect(chat.state.messages.map(({ id, content }) => [id, content])).toEqual([
    [1, "One"], [2, "Answer one"],
    [expect.any(Number), "Two"], [expect.any(Number), "Answer two"],
  ]);
});

it("marks a waiting message as unsent when the server is gone after a failed turn", async () => {
  await open();
  await send("One");
  const first = await admit("t1", "Answer one");
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await step(() => first.receive(failed("t1")));
  Socket.reachable = false;
  await step(() => first.drop());
  await giveUp();

  expect(chat.state.submissionFailed).toBe(true);
  expect(chat.state.messages.at(-1)).toMatchObject({ content: "Two", failedSubmission: true });
});

it("sends a waiting message when the turn before it was refused", async () => {
  await open({
    status: "completed",
    updated_at: 1,
    messages: [saved(1, "user", "One", null), saved(2, "assistant", "Answer one", 1)],
  });
  await step(() => void chat.regenerateLastMessage());
  await pass(1_000);
  await step(() => chat.queueMessage("Two", ["Two"], false));
  expect(asked()).toEqual([]);
  const socket = Socket.all.find((each) =>
    each.commands.some(({ type }) => type === "regenerate"))!;
  await step(() =>
    socket.receive({
      type: "protocol_error", error_code: "regenerate_busy", message: "Busy", retryable: true,
    }),
  );
  await pass(1_000);

  expect(asked()).toEqual(["Two"]);
});

it("sends an unsent edit again before the message waiting behind it", async () => {
  await open({
    status: "completed",
    updated_at: 1,
    messages: [saved(1, "user", "One", null), saved(2, "assistant", "Answer one", 1)],
  });
  Socket.reachable = false;
  await step(() => void chat.editMessage(1, "One, edited"));
  await step(() => chat.queueMessage("Two", ["Two"], false));
  await giveUp();
  const unsent = chat.state.messages.at(-1)!;
  expect(unsent).toMatchObject({ content: "One, edited", failedSubmission: true });
  await comeBack();
  await step(() => void chat.retryFailedSubmission(unsent.id!));
  await pass(1_000);

  expect(asked()).toEqual(["One, edited"]);
  const socket = await admit("t2", "Answer two");
  await step(() => socket.receive(done("t2", 3, null)));
  await pass(1_000);
  expect(asked()).toEqual(["One, edited", "Two"]);
  expect(lastStarted().command).toMatchObject({ parent_message_id: 4 });
});

it("keeps a message waiting while the reworded one before it is sent back unsent", async () => {
  await open({
    status: "completed",
    updated_at: 1,
    messages: [saved(1, "user", "One", null), saved(2, "assistant", "Answer one", 1)],
  });
  Socket.reachable = false;
  await step(() => void chat.sendMessage("Two"));
  await step(() => chat.queueMessage("Three", ["Three"], false));
  await giveUp();
  await comeBack();
  server.refusal = "conversation_changed";
  await step(() => void chat.editMessage(chat.state.messages.at(-1)!.id!, "Two, reworded"));
  await pass(1_000);

  expect(chat.state.messages.at(-1)).toMatchObject({ content: "Two, reworded", failedSubmission: true });
  expect(asked()).toEqual([]);
});

it("keeps a failed answer out of the message the student sends before it is over", async () => {
  const { first, end } = await failedButNotOver();
  await step(() => void chat.sendMessage("Two"));
  await end();
  await pass(400);
  expect(asked()).toEqual(["One", "Two"]);
  expect(lastStarted().socket).not.toBe(first);
  const replays = Socket.all.flatMap((socket) => socket.commands)
    .filter(({ type }) => type === "resume_from");
  expect(replays).toEqual([]);

  const second = await admit("t2", "Answer two");
  expect(chat.state.messages.map(({ id, content }) => [id, content])).toEqual([
    [1, "One"], [2, "Answer one"],
    [expect.any(Number), "Two"], [expect.any(Number), "Answer two"],
  ]);
  await step(() => second.receive(done("t2", 3, 2)));
  await pass(1_000);
  expect(asked()).toEqual(["One", "Two", "Later"]);
});

it("keeps a failed answer out of the retry the student starts before it is over", async () => {
  const { first, end } = await failedButNotOver();
  await step(() => void chat.resendLastMessage());
  await end();
  await pass(400);
  expect(asked()).toEqual(["One"]);
  expect(retries()).toHaveLength(1);
  const [socket] = retries();
  expect(socket).not.toBe(first);

  seq = 0;
  await step(() => {
    socket.receive(event("t2", "session", { session_id: "s1", turn_id: "t2" }));
    socket.receive(event("t2", "content", {}, "Better answer"));
  });
  expect(chat.state.messages.map(({ content }) => content)).toEqual(["One", "Better answer"]);
  await step(() => socket.receive(done("t2", 1, null)));
  await pass(1_000);
  expect(chat.state.messages.slice(0, 2).map(({ id }) => id)).toEqual([1, 2]);
  expect(asked()).toEqual(["One", "Later"]);
});
