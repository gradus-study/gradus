// MIT-licensed project file (not derived from DeepTutor sources).
// Which version and question a waiting or unsent message belongs to.
import assert from "node:assert/strict";
import { test } from "node:test";
import { describeOpenConversation } from "../../core/turn/open-conversation";
import { type SessionDetail } from "../../core/turn/session-message";
import { last, pass, saved } from "./stand-ins";
import {
  page, asked, pending, newConversation, whyAndSo, confirmStop, stopped, backInOldVersion, never,
} from "../helpers/turn-flow-support";

test("says when the question a waiting message was written under is gone", async () => {
  const at = await page([
    ...whyAndSo(), saved(3, "user", "Why really?", null), saved(4, "assistant", "Hm.", 3),
  ]);
  at.flow.conversations.dispatch({ type: "STREAM_START", key: "s1", startedAt: 1 });
  at.flow.add({ content: "Then?", send: ["Then?"], steerable: false });
  const waiting = () => describeOpenConversation(at.flow.conversations.get(), () => "en")
    .queuedMessages.map(({ isForOtherVersion, isQuestionGone }) =>
      [Boolean(isForOtherVersion), Boolean(isQuestionGone)]);
  assert.deepEqual(waiting(), [[false, false]]);
  at.flow.showVersion(null, 1);
  assert.deepEqual(waiting(), [[true, false]]);
  at.flow.conversations.dispatch({
    type: "DELETE_TURN", key: "s1", messageId: 3,
  });
  assert.deepEqual(waiting(), [[false, true]]);
  at.stop();
});

for (const reports of [true, false]) {
  test(`waits for the end of a stopped version ${
    reports ? "that comes" : "that never comes"} after the connection was lost`, async () => {
    const at = await backInOldVersion();
    const sent = at.flow.send("Go on");
    await pass(0);
    confirmStop();
    await pass(0);
    last().drop();
    await pass(5_000);
    assert.deepEqual(asked(), ["Why really?"]);
    if (reports) stopped(3);
    await pass(12_000);

    assert.equal(await sent, reports);
    assert.deepEqual(asked(), ["Why really?", ...(reports ? ["Go on"] : [])]);
    assert.equal(at.problems.length, reports ? 0 : 1);
    if (!reports) {
      // Nothing holds it back for good.
      assert.equal(await Promise.race([at.flow.send("Go on"), pass(5_000).then(() => "late")]), true);
    }
    at.stop();
  });
}

test("speaks of what was written only when something was", async () => {
  for (const [act, hasWords] of [
    [(flow) => flow.send("Go on"), true],
    [(flow) => flow.edit(1, "Why then?"), true],
    [(flow) => flow.regenerate(), false],
    [(flow) => flow.answerAgain(), false],
  ] as [(flow: Awaited<ReturnType<typeof page>>["flow"]) => Promise<unknown>, boolean][]) {
    const at = await backInOldVersion();
    void act(at.flow);
    await pass(16_000);
    assert.deepEqual(at.problems, [{ code: "otherVersionNotStopped", hasWords }]);
    at.stop();
  }
});

test("does not offer the running turn words that are for another version", async () => {
  const at = await backInOldVersion();
  at.flow.add({ content: "For the old one", send: ["For the old one"], steerable: true });
  await pass(1_000);
  assert.deepEqual(last().commands.map(({ type }) => type), ["start_turn"]);
  at.flow.showVersion(null, at.open.messages.find(({ content }) => content === "Why really?")!.id!);
  at.flow.add({ content: "For the new one", send: ["For the new one"], steerable: true });
  await pass(1_000);
  assert.deepEqual(last().commands.slice(1).map(({ content }) => content), ["For the new one"]);
  at.stop();
});

test("keeps another wording that was not sent because the student had left", async () => {
  const at = await backInOldVersion();
  const isSent = at.flow.edit(1, "Why then?");
  await pass(0);
  newConversation(at);
  confirmStop();
  stopped(3);
  await pass(1_000);

  assert.equal(await isSent, false);
  assert.deepEqual(at.problems, [{ code: "editNotSent", title: "Limits" }]);
  await at.flow.reader.read("s1");
  const unsent = () => describeOpenConversation(at.flow.conversations.get(), () => "en").unsentEdit;
  assert.deepEqual([unsent()?.questionId, unsent()?.text], [1, "Why then?"]);
  at.flow.forgetEdit();
  assert.equal(unsent(), null);
  at.stop();
});

test("forgets the wording that was not sent once the question is reworded again", async () => {
  const at = await page(whyAndSo());
  at.flow.conversations.dispatch({
    type: "SET_UNSENT_EDIT", key: "s1", edit: { questionId: 1, text: "Why then?" },
  });
  const isSent = at.flow.edit(1, "Why really?");
  await pass(1_000);
  assert.equal(await isSent, true);
  assert.equal(at.open.unsentEdit, null);
  at.stop();
});

test("says so when the server does not answer in time, and asks again only when told to", async () => {
  let asks = 0;
  const signals: (AbortSignal | undefined)[] = [];
  const at = await page([]);
  await at.ask("Why?");
  last().receive(1, "done", { status: "failed", user_message_id: 1, assistant_message_id: 2 });
  await pass(1_000);
  const real = at.reads.answer;
  at.reads.answer = (_, signal) => {
    asks += 1;
    signals.push(signal);
    return new Promise(() => {});
  };
  void at.flow.retryFailed();
  void at.flow.retryFailed();
  await pass(29_000);
  assert.deepEqual([asks, at.problems.length], [1, 0]);
  await pass(1_100);
  assert.equal(at.problems.length, 1);
  assert.equal(signals[0]?.aborted, true);
  at.reads.answer = () => (asks += 1, real("s1"));
  await at.flow.retryFailed();
  assert.ok(asks > 1);
  at.stop();
});

test("does not go back to a conversation to delete a question that has no saved id yet", async () => {
  const at = await page([]);
  await at.ask("Why?");
  // The turn does not say what it saved.
  last().receive(1, "done", { status: "completed" });
  const slow = pending<SessionDetail>();
  at.reads.answer = () => slow.promise;
  const deleted = at.flow.deleteQuestion(at.open.messages[0].id!);
  const draft = newConversation(at);
  const [{ client_submission_id }] = last().commands;
  at.session.messages = whyAndSo().map((message) =>
    message.id === 1 ? { ...message, metadata: { client_submission_id } } : message);
  slow.resolve(at.session);
  await pass(0);

  assert.deepEqual((await deleted).deletedMessageIds, [1]);
  assert.equal(at.flow.conversations.get().selectedKey, draft().key);
  at.stop();
});
