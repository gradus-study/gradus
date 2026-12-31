import assert from "node:assert/strict";
import { test } from "node:test";
import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";
import { readFailedSubmissions, storeFailedSubmission } from "../../core/turn/failed-submissions";
import {
  SubmissionRecoveryError, type SubmissionReplacementReceipt,
} from "../../core/turn/session-message";
import { draftFailedSubmissionKey } from "../../core/turn/unsent-message";
import { commands, detail, page as chatPage } from "./chat-page";
import { pass, saved, standInBrowser } from "./stand-ins";

standInBrowser();
const A = "11111111-1111-4111-8111-111111111111";
const B = "22222222-2222-4222-8222-222222222222";
const upload = "a".repeat(32);

function page(options: Parameters<typeof chatPage>[0] = {}) {
  return chatPage({
    ...options,
    server: { supportsSubmissionReplacement: async () => true, ...options.server },
  });
}

function keep(edit: boolean, action = false, key = "s1") {
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "synthetic-cache" });
  const command = (id: string) => ({
    type: "start_turn", protocol_version: "8.0", client_submission_id: id,
    ...(key === "s1" ? { session_id: key } : {}), content: "Recovered",
    attachments: [{ type: "upload", upload_id: upload }],
    mastery_answer: action ? { question_id: "q", text: "B" } : null, mastery_skip: null,
  });
  const snapshot = {
    content: "Recovered", capability: "chat", language: "en",
    enabledTools: [], knowledgeBases: [],
    attachments: [{ type: "file", id: upload, filename: "notes.pdf", upload: true }],
    submissionRequest: command(edit ? A : B),
    ...(edit ? {
      replacementRequest: { ...command(B), edited_message_id: 1 },
      replacesSubmissionId: A,
    } : {}),
  };
  if (edit) storeFailedSubmission(key, {
    submissionId: A, content: "Earlier", requestSnapshot: {
      ...snapshot, content: "Earlier", replacementRequest: undefined,
      replacesSubmissionId: undefined,
    },
  });
  storeFailedSubmission(key, { submissionId: B, content: "Recovered", requestSnapshot: snapshot });
}

for (const edit of [false, true]) {
  for (const outcome of ["started", "adopted", "unsupported"] as const) {
    test(`${edit ? "edited" : "ordinary"} migration ${outcome} preserves causal retry and files`, async () => {
      const calls: unknown[][] = [];
      const setup = page({ server: {
        supportsSubmissionReplacement: async () => true,
        replaceSubmission: async (...args) => {
          calls.push(args);
          if (outcome === "unsupported") throw new Error("404 old server");
          if (outcome === "adopted") {
            setup.rows.s1 = detail("s1", [{
              ...saved(3, "user", "Recovered", 2), metadata: { client_submission_id: B },
            }]);
          }
          return {
            status: outcome, session_id: "s1",
            submission_id: outcome === "adopted" ? B : `p9-${B}`,
            turn: { id: "recovered-turn", status: "running" },
          };
        },
      } });
      keep(edit);
      const at = setup.chat.open("s1");
      await pass(0);
      assert.equal(at.messages.get().filter((row) => row.text === "Earlier").length, 0);
      const unsent = at.messages.get().find((row) => row.text === "Recovered")!;
      assert.ok(unsent);
      assert.equal(await at.sendUnsent(unsent.key), outcome !== "unsupported");
      await pass(0);
      assert.equal(calls.length, 1);
      const [original, wire, , recovery] = calls[0] as [
        string, Record<string, unknown>, unknown, unknown,
      ];
      assert.equal(original, B);
      assert.equal(wire.protocol_version, "9.0");
      assert.equal(wire.client_submission_id, `p9-${B}`);
      assert.equal(wire.content, "Recovered");
      assert.deepEqual(wire.attachments, [{ type: "upload", upload_id: upload }]);
      assert.deepEqual(recovery, { intent: "retry", predecessorId: edit ? A : undefined });
      assert.equal(Object.hasOwn(wire, "mastery_answer"), false);
      assert.equal(Object.hasOwn(wire, "mastery_skip"), false);
      assert.deepEqual(commands("start_turn"), []);
      const copies = readFailedSubmissions("s1");
      if (outcome === "adopted") {
        assert.deepEqual(copies, []);
        assert.equal(at.messages.get().filter((row) => row.text === "Recovered").length, 1);
        assert.equal(at.messages.get().find((row) => row.text === "Recovered")?.state, "sent");
      } else {
        assert.ok(copies.some((copy) => copy.content === "Recovered"));
        const snapshot = copies.at(-1)!.requestSnapshot as Record<string, unknown>;
        assert.equal(snapshot.replacementIntent, "retry");
        assert.equal(snapshot.replacementPredecessorId, edit ? A : undefined);
      }
      setup.leave();
    });
  }
}

test("retired answers remain review-only and cannot replay or become an ordinary message", async () => {
  const calls: unknown[] = [];
  const setup = page({ server: {
    supportsSubmissionReplacement: async () => true,
    replaceSubmission: async (...args) => { calls.push(args); throw new Error("must not send"); },
  } });
  keep(false, true);
  const at = setup.chat.open("s1");
  await pass(0);
  const unsent = at.messages.get().find((row) => row.text === "Recovered")!;
  assert.equal(await at.sendUnsent(unsent.key), false);
  assert.equal(await at.editQuestion(unsent.key, "ordinary now"), false);
  assert.deepEqual(calls, []);
  assert.deepEqual(commands("start_turn"), []);
  assert.equal(readFailedSubmissions("s1")[0].retryRequiresReview, true);
  setup.leave();
});

for (const edit of [false, true]) {
  test(`lost ${edit ? "edit" : "ordinary"} recovery receipt cannot falsely accept edited text`, async () => {
    const calls: unknown[] = [];
    const setup = page({ server: {
      replaceSubmission: async (...args) => { calls.push(args); throw new Error("receipt lost"); },
    } });
    keep(edit);
    let at = setup.chat.open("s1");
    await pass(0);
    assert.equal(await at.sendUnsent(at.messages.get().at(-1)!.key), false);
    setup.chat.open("s2");
    await pass(0);
    at = setup.chat.open("s1");
    await pass(0);
    // The successor is still uncertain in this browser, but was saved meanwhile.
    setup.rows.s1 = detail("s1", [{
      ...saved(3, "user", "Recovered", 2), metadata: { client_submission_id: `p9-${B}` },
    }]);
    assert.equal(await at.editQuestion(at.messages.get().at(-1)!.key, "New wording"), false);
    assert.equal(calls.length, 1);
    assert.equal(at.messages.get().at(-1)!.text, "Recovered");
    assert.ok(readFailedSubmissions("s1", true).some((copy) => copy.content === "Recovered"));
    assert.deepEqual(commands("start_turn"), []);
    setup.leave();
  });

  test(`saved ${edit ? "edit" : "ordinary"} successor retires its whole chain across refreshes`, async () => {
    const setup = page({ server: {
      replaceSubmission: async () => { throw new Error("receipt lost"); },
    } });
    keep(edit);
    const at = setup.chat.open("s1");
    await pass(0);
    await at.sendUnsent(at.messages.get().at(-1)!.key);
    setup.rows.s1 = detail("s1", [{
      ...saved(3, "user", "Recovered", 2), metadata: { client_submission_id: `p9-${B}` },
    }]);
    for (let refresh = 0; refresh < 3; refresh++) {
      setup.chat.open("s2");
      await pass(0);
      const reopened = setup.chat.open("s1");
      await pass(0);
      assert.deepEqual(readFailedSubmissions("s1", true), []);
      assert.deepEqual(reopened.messages.get().map((row) => [row.text, row.state]),
        [["Recovered", "sent"]]);
    }
    setup.leave();
  });
}

for (const active of [false, true]) {
  test(`adoption refreshes in the background and follows ${active ? "one active" : "no historical"} turn`, async () => {
    let answer!: (value: SubmissionReplacementReceipt) => void;
    // Keep the real server boundary pending while a different conversation is opened.
    const setup = page({ server: {
      replaceSubmission: () => new Promise((resolve) => { answer = resolve; }),
    } });
    keep(false);
    const at = setup.chat.open("s1");
    await pass(0);
    const waiting = at.sendUnsent(at.messages.get().at(-1)!.key);
    await pass(0);
    const other = setup.chat.open("s2");
    await pass(0);
    setup.rows.s1 = detail("s1", [{
      ...saved(3, "user", "Recovered", 2), metadata: { client_submission_id: B },
    }], active ? {
      status: "running", updated_at: 1_000,
      active_turns: [{
        id: "live", turn_id: "live", session_id: "s1", capability: "chat",
        status: "running", error: "", created_at: 1, updated_at: 1, last_seq: 0,
      }],
    } : {});
    answer({ status: "adopted", session_id: "s1", submission_id: B,
      turn: { id: active ? "live" : "completed", status: active ? "running" : "completed" } });
    assert.equal(await waiting, true);
    await pass(1_000);
    assert.equal(setup.chat.open("s2"), other);
    assert.deepEqual(commands("subscribe_turn").map((command) => command.turn_id), active ? ["live"] : []);
    assert.deepEqual(commands("start_turn"), []);
    const next = other.ask({ text: "Still in the selected conversation" });
    await pass(1_000);
    assert.deepEqual(commands("start_turn").map((command) => command.session_id), ["s2"]);
    await next;
    setup.leave();
  });
}

test("new draft adoption binds the server session without starting another turn", async () => {
  const setup = page({ server: {
    replaceSubmission: async () => ({
      status: "adopted", session_id: "s1", submission_id: B,
      turn: { id: "completed", status: "completed" },
    }),
  } });
  keep(false, false, draftFailedSubmissionKey());
  setup.rows.s1 = detail("s1", [{
    ...saved(3, "user", "Recovered", null), metadata: { client_submission_id: B },
  }]);
  const draft = setup.chat.start();
  await pass(0);
  assert.equal(await draft.sendUnsent(draft.messages.get().at(-1)!.key), true);
  await pass(0);
  assert.deepEqual(draft.messages.get().map((row) => row.text), ["Recovered"]);
  assert.equal(setup.chat.open("s1"), draft);
  assert.deepEqual(commands("subscribe_turn"), []);
  assert.deepEqual(commands("start_turn"), []);
  assert.deepEqual(readFailedSubmissions(draftFailedSubmissionKey(), true), []);
  setup.leave();
});

test("an adoption received after account switch cannot load history or clear the old copy", async () => {
  let answer!: (value: SubmissionReplacementReceipt) => void;
  const setup = page({ server: {
    replaceSubmission: () => new Promise((resolve) => { answer = resolve; }),
  } });
  keep(false);
  const at = setup.chat.open("s1");
  await pass(0);
  const waiting = at.sendUnsent(at.messages.get().at(-1)!.key);
  await pass(0);
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "other-account" });
  answer({ status: "adopted", session_id: "s1", submission_id: B,
    turn: { id: "completed", status: "completed" } });
  await waiting;
  await pass(0);
  assert.equal(at.status.get().phase, "accountChanged");
  assert.deepEqual(at.messages.get(), []);
  assert.deepEqual(commands("subscribe_turn"), []);
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "synthetic-cache" });
  assert.ok(readFailedSubmissions("s1", true).some((copy) => copy.content === "Recovered"));
  setup.leave();
});

for (const reason of ["pending", "review"] as const) {
  test(`recovery ${reason} keeps the text and files with a distinguishable next action`, async () => {
    let calls = 0;
    const setup = page({ server: {
      replaceSubmission: async () => { calls++; throw new SubmissionRecoveryError(reason); },
    } });
    keep(false);
    const at = setup.chat.open("s1");
    await pass(0);
    const row = at.messages.get().at(-1)!;
    assert.equal(await at.sendUnsent(row.key), false);
    assert.deepEqual(setup.problems, [{
      code: reason === "pending" ? "submissionRecoveryPending" : "submissionRecoveryReview",
    }]);
    const copy = readFailedSubmissions("s1").at(-1)!;
    assert.equal(copy.content, "Recovered");
    assert.equal(copy.retryRequiresReview === true, reason === "review");
    assert.equal(await at.sendUnsent(row.key), false);
    assert.equal(calls, reason === "pending" ? 2 : 1);
    assert.deepEqual(commands("start_turn"), []);
    setup.leave();
  });
}

for (const edit of [false, true]) {
  for (const reason of ["pending", "review", "offline"] as const) {
    test(`refreshed ${edit ? "edit" : "ordinary"} successor stays visible after ${reason}`, async () => {
      const calls: unknown[][] = [];
      const setup = page({ server: {
        replaceSubmission: async (...args) => {
          calls.push(args);
          if (calls.length === 1 || reason === "offline") throw new Error("connection lost");
          throw new SubmissionRecoveryError(reason);
        },
      } });
      keep(edit);
      let at = setup.chat.open("s1");
      await pass(0);
      assert.equal(await at.sendUnsent(at.messages.get().at(-1)!.key), false);
      setup.chat.open("s2");
      await pass(0);
      at = setup.chat.open("s1");
      await pass(0);
      const row = at.messages.get().at(-1)!;
      assert.equal(await at.sendUnsent(row.key), false);
      assert.equal(calls.length, 2);
      assert.equal(calls[1][0], B);
      assert.deepEqual(calls[1][3], { intent: "retry", predecessorId: edit ? A : undefined });
      assert.equal(at.messages.get().filter((item) => item.text === "Recovered").length, 1);
      assert.equal(at.messages.get().at(-1)!.key, row.key);
      const copy = readFailedSubmissions("s1").at(-1)!;
      assert.equal(copy.submissionId, `p9-${B}`);
      assert.equal(copy.content, "Recovered");
      assert.equal(copy.retryRequiresReview === true, reason === "review");
      assert.deepEqual((copy.requestSnapshot as { attachments: unknown[] }).attachments,
        [{ type: "file", id: upload, filename: "notes.pdf", upload: true }]);
      assert.deepEqual(commands("start_turn"), []);
      setup.leave();
    });
  }
}

test("draft adoption moves only visible copies, not another tab's interleaved write", async () => {
  let answer!: (value: SubmissionReplacementReceipt) => void;
  const setup = page({ server: {
    replaceSubmission: () => new Promise((resolve) => { answer = resolve; }),
  } });
  const storageKey = draftFailedSubmissionKey();
  keep(false, false, storageKey);
  const visible = "33333333-3333-4333-8333-333333333333";
  const otherTab = "44444444-4444-4444-8444-444444444444";
  const saveCopy = (id: string, content: string) => storeFailedSubmission(storageKey, {
    submissionId: id, content, requestSnapshot: {
      content, capability: "chat", language: "en", enabledTools: [], knowledgeBases: [],
      submissionRequest: {
        type: "start_turn", protocol_version: "9.0", client_submission_id: id, content,
      },
    },
  });
  saveCopy(visible, "This page's other copy");
  const draft = setup.chat.start();
  await pass(0);
  assert.deepEqual(draft.messages.get().map((row) => row.text),
    ["Recovered", "This page's other copy"]);
  const waiting = draft.sendUnsent(draft.messages.get()[0].key);
  await pass(0);
  saveCopy(otherTab, "Only the other tab sees this");
  setup.rows.s1 = detail("s1", [{
    ...saved(3, "user", "Recovered", null), metadata: { client_submission_id: B },
  }]);
  answer({ status: "adopted", session_id: "s1", submission_id: B,
    turn: { id: "completed", status: "completed" } });
  assert.equal(await waiting, true);
  await pass(0);
  assert.deepEqual(readFailedSubmissions(storageKey, true).map((row) => row.submissionId), [otherTab]);
  assert.deepEqual(readFailedSubmissions("s1", true).map((row) => row.submissionId), [visible]);
  assert.deepEqual(draft.messages.get().map((row) => row.text),
    ["Recovered", "This page's other copy"]);
  assert.deepEqual(commands("start_turn"), []);
  setup.leave();
});

for (const outcome of ["started", "adopted"] as const) {
  test(`a ${outcome} edit recovery keeps another tab's competing wording of the same root`, async () => {
    const D = "44444444-4444-4444-8444-444444444444";
    let answer!: (value: SubmissionReplacementReceipt) => void;
    const setup = page({ server: {
      replaceSubmission: (original) => original === D
        ? Promise.reject(new SubmissionRecoveryError("review"))
        : new Promise((resolve) => { answer = resolve; }),
    } });
    keep(true);
    const at = setup.chat.open("s1");
    await pass(0);
    const waiting = at.sendUnsent(at.messages.get().at(-1)!.key);
    await pass(0);
    const command = (id: string, content: string) => ({
      type: "start_turn", protocol_version: "8.0", client_submission_id: id,
      session_id: "s1", content, mastery_answer: null, mastery_skip: null,
    });
    storeFailedSubmission("s1", {
      submissionId: D, content: "Different unsent wording", requestSnapshot: {
        content: "Different unsent wording", capability: "chat", language: "en",
        enabledTools: [], knowledgeBases: [], replacesSubmissionId: A,
        replacementRootSubmissionId: A,
        submissionRequest: command(A, "Earlier"),
        replacementRequest: { ...command(D, "Different unsent wording"), edited_message_id: 1 },
      },
    });
    const admittedId = outcome === "adopted" ? B : `p9-${B}`;
    setup.rows.s1 = detail("s1", [{
      ...saved(3, "user", "Recovered", 2), metadata: { client_submission_id: admittedId },
    }]);
    answer({ status: outcome, session_id: "s1", submission_id: admittedId,
      turn: { id: "accepted", status: outcome === "started" ? "running" : "completed" } });
    assert.equal(await waiting, true);
    const competitor = readFailedSubmissions("s1", true).find((copy) => copy.submissionId === D);
    assert.equal(competitor?.content, "Different unsent wording");
    assert.equal(readFailedSubmissions("s1", true).some((copy) =>
      copy.submissionId === A || copy.submissionId === B), false);
    setup.leave();
    const refreshed = page({ server: {
      replaceSubmission: async () => { throw new SubmissionRecoveryError("review"); },
    } });
    refreshed.rows.s1 = setup.rows.s1;
    const restored = refreshed.chat.open("s1");
    await pass(0);
    const other = restored.messages.get().find((row) => row.text === "Different unsent wording")!;
    assert.ok(other, "the competing text must survive a refresh");
    assert.equal(await restored.sendUnsent(other.key), false);
    assert.equal(readFailedSubmissions("s1").at(-1)?.content, "Different unsent wording");
    assert.equal(readFailedSubmissions("s1").at(-1)?.retryRequiresReview, true);
    assert.deepEqual(commands("start_turn"), []);
    refreshed.leave();
  });
}

test("accepting a current edit keeps another tab's competing wording through saved-row reconciliation", async () => {
  const D = "44444444-4444-4444-8444-444444444444";
  let answer!: (value: SubmissionReplacementReceipt) => void;
  const setup = page({ server: {
    replaceSubmission: () => new Promise((resolve) => { answer = resolve; }),
  } });
  const keepCurrent = (id: string, content: string, predecessor?: string) =>
    storeFailedSubmission("s1", {
      submissionId: id, content, requestSnapshot: {
        content, capability: "chat", language: "en", enabledTools: [], knowledgeBases: [],
        submissionRequest: {
          type: "start_turn", protocol_version: "9.0", client_submission_id: id, content,
        },
        ...(predecessor ? {
          replacesSubmissionId: predecessor, replacementRootSubmissionId: A,
          replacementRequest: {
            type: "start_turn", protocol_version: "9.0", client_submission_id: id, content,
          },
        } : {}),
      },
    });
  keepCurrent(A, "Earlier");
  keepCurrent(B, "My current edit", A);
  const at = setup.chat.open("s1");
  await pass(0);
  const waiting = at.sendUnsent(at.messages.get().at(-1)!.key);
  await pass(0);
  keepCurrent(D, "Other tab's current edit", A);
  const sibling = readFailedSubmissions("s1", true).find((copy) => copy.submissionId === D);
  answer({ status: "started", session_id: "s1", submission_id: B,
    turn: { id: "accepted", status: "running" } });
  assert.equal(await waiting, true);
  assert.deepEqual(readFailedSubmissions("s1", true).find((copy) => copy.submissionId === D), sibling);
  assert.equal(readFailedSubmissions("s1", true).some((copy) => copy.submissionId === A), false);
  setup.leave();
  const refreshed = page();
  refreshed.rows.s1 = detail("s1", [{
    ...saved(3, "user", "My current edit", 2), metadata: { client_submission_id: B },
  }]);
  const restored = refreshed.chat.open("s1");
  await pass(0);
  assert.deepEqual(readFailedSubmissions("s1", true), [sibling]);
  assert.deepEqual(restored.messages.get().map((row) => row.text),
    ["My current edit", "Other tab's current edit"]);
  assert.deepEqual(commands("start_turn"), []);
  refreshed.leave();
});
