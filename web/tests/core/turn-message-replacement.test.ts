// MIT-licensed project file (not derived from DeepTutor sources).
// A whole turn without any interface: the real connection and conversation parts over a stand-in
// socket and server.
import assert from "node:assert/strict";

import { mock, test } from "node:test";


import { AttachmentsRefusedError } from "../../core/turn/attachments";

import { buildVisiblePath } from "../../core/turn/message-branches";

import { createMessageList } from "../../core/turn/messages";

import { buildDeepResearchMerge, researchFollowupStatus } from "../../core/turn/research";

import { readFailedSubmissions } from "../../core/turn/failed-submissions";

import { describeOpenConversation } from "../../core/turn/open-conversation";

import {
  ConversationChangedError,
  type SessionDetail,
  type SessionMessage,
  type SubmissionReplacementReceipt,
} from "../../core/turn/session-message";

import { createTurnFlow, type TurnFlowOptions } from "../../core/turn/turn-flow";

import type { ConversationServer } from "../../core/turn/conversation-server";

import type { TurnNotice, TurnProblem } from "../../core/turn/turn-report";

import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";

import { last, pass, saved, Socket, standInBrowser, type Json } from "./stand-ins";
import * as support from "../helpers/turn-flow-support";
const page = support.page;
const anotherAccount = support.anotherAccount;
const asked = support.asked;
const stoppedHalfway = support.stoppedHalfway;
const inline = support.inline;
const pending = support.pending;
const refuse = support.refuse;
const newConversation = support.newConversation;
const whyAndSo = support.whyAndSo;
const cancels = support.cancels;
const confirmStop = support.confirmStop;
const stopped = support.stopped;
const askUser = support.askUser;
const parents = support.parents;
const backInOldVersion = support.backInOldVersion;
const reportText = support.reportText;
const researchPage = support.researchPage;
const finishReport = support.finishReport;
const pageGoingOffline = support.pageGoingOffline;
const ownSettings = support.ownSettings;
const started = support.started;
const never = support.never;
const unsentCopies = support.unsentCopies;



test("asks the server once about a failed question, and says nothing to another account", async () => {
  const slow = pending<SessionDetail>();
  let asks = 0;
  const at = await page([]);
  await at.ask("Why?");
  last().receive(1, "done", { status: "failed", user_message_id: 1, assistant_message_id: 2 });
  at.reads.answer = () => (asks += 1, slow.promise);
  void at.flow.retryFailed();
  void at.flow.retryFailed();
  assert.equal(asks, 1);
  anotherAccount(at);
  slow.reject(new Error("offline"));
  await pass(200);

  assert.deepEqual(at.problems, []);
  at.stop();
});


test("does not write an answer again for another account", async () => {
  const messages = [saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)];
  const slow = pending<SessionDetail>();
  const at = await page([]);
  await at.ask("Why?");
  // The turn does not say what it saved, so the rows have to be looked up.
  last().receive(1, "done", { status: "failed" });
  at.reads.answer = () => slow.promise;
  void at.flow.regenerate();
  anotherAccount(at);
  at.reads.answer = async () => at.session;
  at.session.messages = messages;
  await at.flow.reader.read("s1");
  slow.resolve(at.session);
  await pass(1_000);

  assert.equal(at.open.messages[1].content, "So.");
  assert.equal(Socket.all.flatMap(({ commands }) => commands)
    .some(({ type }) => type === "regenerate"), false);
  at.stop();
});


test("forgets a returned message and what was still to be said with the account", async () => {
  const at = await page([]);
  await at.ask("Why?");
  refuse("attachment_unavailable");
  assert.equal(at.flow.state.get().returned.s1?.content, "Why?");
  await at.ask("Why not?");
  const before = at.problems.length;
  at.flow.conversations.step(() => {
    refuse("regenerate_busy");
    anotherAccount(at);
  });

  assert.deepEqual(at.flow.state.get().returned, {});
  assert.equal(at.problems.length, before);
  at.stop();
});


test("does not put the answer of a stopped retry in the place of a later message", async () => {
  const at = await page([saved(1, "user", "Why?", null), saved(2, "assistant", "So.", 1)]);
  await at.flow.regenerate();
  await at.flow.stop();
  await at.ask("Next");
  refuse("start_turn_rejected");

  assert.equal(at.open.messages.at(-1)!.content, "Next");
  assert.equal(at.open.messages.at(-1)!.failedSubmission, true);
  at.stop();
});


test("does not give the turn that waits a reply to a question of another turn", async () => {
  const at = await page([]);
  await at.ask("Why?");
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "tool_result", {
    tool_call_id: "c",
    tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } },
  });
  const replies = () => Socket.all.flatMap(({ commands }) => commands)
    .filter(({ type }) => type === "submit_user_reply").map(({ turn_id, text }) => [turn_id, text]);

  const old = at.flow.reply({ text: "Old", turnId: "t0" });
  await pass(0);
  assert.deepEqual(replies(), []);
  assert.equal(await old, false);
  // Nothing confirms this one before the page is gone.
  const lost = assert.rejects(at.flow.reply({ text: "New", turnId: "t1" }));
  await pass(0);
  assert.deepEqual(replies(), [["t1", "New"]]);
  at.stop();
  await lost;
});


test("opens no connection for a reply after the end", async () => {
  const at = await page([]);
  await at.ask("Why?");
  last().receive(1, "session", { session_id: "s1", turn_id: "t1" });
  last().receive(2, "tool_result", {
    tool_call_id: "c",
    tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } },
  });
  at.stop();

  assert.equal(await at.flow.reply("A"), false);
  assert.equal(Socket.all.length, 1);
});


test("puts a failed answer back when the question cannot be sent again", async () => {
  let isDown = false;
  const at = await page([], {
    server: {
      uploadInlineFiles: async (files) => isDown ? Promise.reject(new Error()) : files,
    },
  });
  void at.flow.send("Why?", inline);
  await pass(1_000);
  last().receive(1, "content", {}, "Half an ans");
  last().receive(2, "done", { status: "failed" });
  isDown = true;
  await at.flow.retryFailed();
  await pass(0);

  assert.deepEqual(at.problems, [{ code: "filesNotUploaded" }]);
  assert.deepEqual(at.open.messages.map(({ content }) => content), ["Why?", "Half an ans"]);
  assert.deepEqual(asked(), ["Why?"]);
  at.stop();
});


test("does not send a reworded unsent message in a conversation opened meanwhile", async () => {
  const supported = pending<boolean>();
  const replaced: string[] = [];
  const at = await page([], {
    server: {
      supportsSubmissionReplacement: () => supported.promise,
      replaceSubmission: async (id) => (replaced.push(id), Promise.reject(new Error())),
    },
  });
  const draft = newConversation(at);
  await at.ask("Old words");
  await at.flow.stop();
  const edited = at.flow.edit(draft().messages[0].id!, "New words");
  await at.flow.reader.read("s1");
  supported.resolve(true);
  await pass(1_000);

  assert.equal(await edited, false);
  assert.deepEqual([replaced, at.open.messages], [[], []]);
  const [message] = draft().messages;
  assert.deepEqual([message.content, message.failedSubmission], ["Old words", true]);
  at.stop();
});


for (const does of ["starts a conversation", "asks something else"]) {
  test(`does not send a reworded question when the student ${does} meanwhile`, async () => {
    const at = await page([]);
    await at.ask("Why?");
    // The turn does not say what it saved, so the question has to be looked up.
    last().receive(1, "done", { status: "failed" });
    const slow = pending<SessionDetail>();
    at.reads.answer = () => slow.promise;
    const [question] = at.open.messages;
    const edited = at.flow.edit(question.id!, "Why not?");
    const draft = does === "starts a conversation" ? newConversation(at) : undefined;
    if (!draft) await at.ask("And then?");
    slow.resolve({
      ...at.session,
      messages: [
        {
          ...saved(1, "user", "Why?", null),
          metadata: { client_submission_id: question.failedSubmissionId },
        },
        saved(2, "assistant", "So.", 1),
      ],
    });
    await pass(1_000);

    assert.equal(await edited, false);
    assert.deepEqual(asked(), draft ? ["Why?"] : ["Why?", "And then?"]);
    if (draft) assert.deepEqual(draft().messages, []);
    assert.equal(at.open.messages[0].content, "Why?");
    at.stop();
  });
}


for (const leaves of ["conversation", "account"]) {
  test(`does not take a reworded message along to another ${leaves}`, async () => {
    // The answer to the first try is lost, so the browser keeps the new wording to repeat it.
    const first = await page([], {
      server: {
        supportsSubmissionReplacement: async () => true,
        replaceSubmission: () => Promise.reject(new Error()),
      },
    });
    await first.ask("Old words");
    await first.flow.stop();
    assert.equal(await first.flow.edit(first.open.messages[0].id!, "New words"), false);
    first.stop();

    const supported = pending<boolean>();
    const at = await page([], {
      server: {
        supportsSubmissionReplacement: () => supported.promise,
        replaceSubmission: () => Promise.reject(new AttachmentsRefusedError([])),
      },
    });
    const message = at.open.messages.find(
      ({ requestSnapshot }) => requestSnapshot?.replacesSubmissionId,
    )!;
    const retried = at.flow.retryUnsent(message.id!);
    if (leaves === "account") {
      anotherAccount(at);
      await at.flow.reader.read("s1");
    } else {
      newConversation(at);
    }
    supported.resolve(true);
    await pass(1_000);

    assert.equal(await retried, false);
    assert.deepEqual(at.flow.state.get().returned, {});
    if (leaves === "account") {
      assert.deepEqual(at.open.messages, []);
      // The browser still has it for the account that wrote it.
      updateRecoveryPrincipal({ enabled: false, authenticated: true });
      await at.flow.reader.read("s1");
    }
    assert.equal(at.open.messages.some(({ content }) => content === "New words"), true);
    at.stop();
  });
}


for (const does of ["retries it again", "had reworded it"]) {
  test(`sends an unsent message once when the student comes back and ${does}`, async () => {
    // The browser keeps the new wording, because the answer to the first try is lost.
    const first = await page([], {
      server: {
        supportsSubmissionReplacement: async () => true,
        replaceSubmission: () => Promise.reject(new Error()),
      },
    });
    await first.ask("Old words");
    await first.flow.stop();
    assert.equal(await first.flow.edit(first.open.messages[0].id!, "New words"), false);
    first.stop();

    const supported = pending<boolean>();
    let requests = 0;
    const at = await page([], {
      server: {
        supportsSubmissionReplacement: () => supported.promise,
        replaceSubmission: async (_, request) => {
          requests += 1;
          return {
            status: "started", session_id: "s1",
            submission_id: String(request.client_submission_id),
            turn: { id: "t2", status: "running" },
          };
        },
      },
    });
    const again = does === "had reworded it" ? "Newer words" : "New words";
    const retry = () => {
      const { id } = at.open.messages.find(
        ({ requestSnapshot }) => requestSnapshot?.replacesSubmissionId,
      )!;
      return again === "New words" ? at.flow.retryUnsent(id!) : at.flow.edit(id!, again);
    };
    const sent = [retry()];
    newConversation(at);
    await at.flow.reader.read("s1");
    if (again === "New words") sent.push(retry());
    supported.resolve(true);
    await pass(1_000);

    assert.equal((await Promise.all(sent)).every(Boolean), true);
    // Before a new wording, the one before is settled.
    assert.equal(requests, again === "New words" ? 1 : 2);
    assert.deepEqual(at.open.messages.map(({ content }) => content), [again, ""]);
    at.stop();
  });
}


test("does not miss the message that a reworded one has replaced", async () => {
  const at = await page([], {
    server: {
      supportsSubmissionReplacement: async () => true,
      replaceSubmission: async () => ({
        status: "started", session_id: "s2", submission_id: "new",
        turn: { id: "t2", status: "running" },
      }),
    },
  });
  const draft = newConversation(at);
  await at.ask("Old words");
  await at.flow.stop();
  assert.equal(await at.flow.edit(draft().messages[0].id!, "New words"), true);
  await pass(200);
  last().receive(1, "session", { session_id: "s2", turn_id: "t2" }, "", {
    session_id: "s2", turn_id: "t2",
  });

  assert.deepEqual(at.problems, []);
  assert.deepEqual(
    at.flow.conversations.get().sessions.s2.messages.map(({ content }) => content),
    ["New words", ""],
  );
  at.stop();
});


for (const taken of [true, false]) {
  test(`stays with the unsent message when its last wording ${taken ? "arrived" : "was refused"} late`,
    async () => {
      const settled = pending<SubmissionReplacementReceipt>();
      let tries = 0;
      const at = await page([], {
        server: {
          supportsSubmissionReplacement: async () => true,
          replaceSubmission: () =>
            (tries += 1) === 1 ? Promise.reject(new Error()) : settled.promise,
        },
      });
      const draft = newConversation(at);
      await at.ask("Old words");
      await at.flow.stop();
      const { id } = draft().messages[0];
      // Whether this one has arrived is not known, so it is asked for again before the next.
      assert.equal(await at.flow.edit(id!, "New words"), false);
      const edited = at.flow.edit(id!, "Newer words");
      await pass(0);
      await at.flow.reader.read("s1");
      if (taken) {
        settled.resolve({
          status: "started", session_id: "s2", submission_id: "new",
          turn: { id: "t2", status: "running" },
        });
      } else {
        settled.reject(new ConversationChangedError());
      }
      await pass(1_000);

      assert.equal(await edited, false);
      assert.equal(tries, 2);
      assert.deepEqual(at.open.messages, []);
      assert.equal(draft().messages[0].content, "Old words");
      at.stop();
    });
}


for (const outcome of ["is taken", "is held back", "needs another file"]) {
  test(`forgets the earlier wordings once a later one ${outcome}`, async () => {
    let isDown = true;
    let isLast = false;
    const requests: unknown[] = [];
    const at = await page([], {
      server: {
        supportsSubmissionReplacement: async () => true,
        // The first answer to each wording is lost, except for the last one. The one before is
        // asked for again before the next.
        replaceSubmission: async (_, request) => {
          const isRepeated = requests.includes(request.client_submission_id);
          requests.push(request.client_submission_id);
          if (!isRepeated && isDown) throw new Error("offline");
          if (isLast && !isRepeated && outcome === "is held back") {
            throw new ConversationChangedError();
          }
          if (isLast && !isRepeated && outcome === "needs another file") {
            throw new AttachmentsRefusedError([]);
          }
          return {
            status: "started", session_id: "s1",
            submission_id: String(request.client_submission_id),
            turn: { id: "t2", status: "running" },
          };
        },
      },
    });
    await at.ask("Wording 1");
    await at.flow.stop();
    const { id } = at.open.messages[0];
    for (const text of ["Wording 2", "Wording 3"]) {
      assert.equal(await at.flow.edit(id!, text), false);
      await pass(100);
    }
    isDown = false;
    isLast = true;
    assert.equal(await at.flow.edit(id!, "Wording 4"), true);
    assert.equal(requests.length, 5);
    const returned = at.flow.state.get().returned.s1?.content;
    await at.flow.reader.read("s1");

    // The browser's copy of the last one stays until the server is seen to have it.
    assert.deepEqual(
      at.open.messages.filter(({ role }) => role === "user").map(({ content }) => content),
      outcome === "needs another file" ? [] : ["Wording 4"],
    );
    assert.equal(returned, outcome === "needs another file" ? "Wording 4" : undefined);
    at.stop();
  });
}