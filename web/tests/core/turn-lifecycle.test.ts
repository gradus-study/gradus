// MIT-licensed project file (not derived from DeepTutor sources).
// Starting, stopping and being busy: what a page may do before, during and after a message is sent.
import assert from "node:assert/strict";
import { mock, test } from "node:test";
import { createTurnFlow } from "../../core/turn/turn-flow";
import type { ConversationServer } from "../../core/turn/conversation-server";
import { last, pass, Socket } from "./stand-ins";
import {
  page, anotherAccount, asked, inline, pending, started, never,
} from "../helpers/turn-flow-support";


test("is busy from the moment a message is sent", async () => {
  let arrive = () => {};
  const upload = new Promise<void>((resolve) => void (arrive = resolve));
  const at = await page([], {
    server: { uploadInlineFiles: async () => (await upload, [{ type: "image", id: "u" }]) },
  });
  void at.flow.send("First", inline);
  at.flow.add({ content: "Second", send: ["Second"], steerable: false });
  await pass(200);
  assert.deepEqual(asked(), []);
  arrive();
  await pass(1_000);

  assert.deepEqual(asked(), ["First"]);
  at.stop();
});

test("goes on with the next message when the one before is not sent", async () => {
  let fail = () => {};
  const upload = new Promise<never>((_, reject) => void (fail = () => reject(new Error())));
  const at = await page([], { server: { uploadInlineFiles: () => upload } });
  void at.flow.send("First", inline);
  at.flow.add({ content: "Second", send: ["Second"], steerable: false });
  await pass(200);
  fail();
  await pass(1_000);

  assert.deepEqual(at.problems, [{ code: "filesNotUploaded" }]);
  assert.deepEqual(asked(), ["Second"]);
  at.stop();
});

test("reports once the state is right, and lives with an interface that fails", async (t) => {
  const failed = t.mock.method(console, "error", () => {});
  const states: boolean[] = [];
  const at = await page([], {
    onProblem: () => {
      states.push(at.open.isStreaming);
      throw new Error("broken interface");
    },
  });
  await at.ask("Why?");
  last().receive(0, "protocol_error", {}, "", {
    error_code: "regenerate_busy", message: "Busy", retryable: true,
  });

  assert.deepEqual(states, [false]);
  assert.equal(failed.mock.callCount(), 1);
  await at.ask("Again?");
  assert.deepEqual(asked(), ["Why?", "Again?"]);
  at.stop();
});

test("works until the last one who started it has left", async () => {
  const at = await page([]);
  const stop = at.flow.start();
  at.stop();
  at.stop();
  await at.ask("Why?");
  const socket = last();
  assert.equal(socket.readyState, 1);
  stop();
  assert.equal(socket.readyState, 3);

  assert.equal(await at.flow.send("Too late"), false);
  await at.flow.regenerate();
  await at.flow.retryFailed();
  await pass(1_000);
  assert.deepEqual(asked(), ["Why?"]);
  assert.equal(Socket.all.length, 1);
  assert.equal(at.open.messages.some(({ content }) => content === "Too late"), false);
});

test("does not take a message before it is started", () => {
  const flow = createTurnFlow({
    server: {} as ConversationServer,
    language: () => "en", answerTimeoutMs: () => 1, onProblem: () => {}, onNotice: () => {},
  });
  assert.throws(() => void flow.send("Why?"), /start\(\)/);
  assert.deepEqual(flow.conversations.get().sessions, {});
});

for (const arrives of [true, false]) {
  test(`drops a message whose file ${arrives ? "arrives" : "fails"} for another account`, async () => {
    const upload = pending<never[]>();
    const at = await page([], { server: { uploadInlineFiles: () => upload.promise } });
    const sent = at.flow.send("First", inline);
    anotherAccount(at);
    await at.flow.reader.read("s1");
    if (arrives) upload.resolve([]);
    else upload.reject(new Error());
    await pass(1_000);

    assert.equal(await sent, false);
    assert.deepEqual([asked(), at.problems, at.open.messages], [[], [], []]);
    at.stop();
  });
}