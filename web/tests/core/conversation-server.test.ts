// MIT-licensed project file (not derived from DeepTutor sources).
// The requests a conversation makes when nobody hands it others.
import assert from "node:assert/strict";
import { afterEach, beforeEach, mock, test } from "node:test";

import { AttachmentsRefusedError } from "../../core/turn/attachments";
import { conversationServer, turnSettingsServer } from "../../core/turn/conversation-server";
import { ConversationChangedError } from "../../core/turn/session-message";
import { createTurnFlow } from "../../core/turn/turn-flow";
import { updateRecoveryPrincipal } from "../../core/account/recovery-principal";

interface Asked { method: string; path: string; body: unknown }

const realFetch = globalThis.fetch;
let asked: Asked[] = [];
let answer: (request: Asked) => { status?: number; headers?: Record<string, string>; body: unknown };

beforeEach(() => {
  asked = [];
  globalThis.fetch = async (input, init) => {
    const url = new URL(String(input), "http://localhost");
    const request = {
      method: init?.method ?? "GET", path: url.pathname,
      body: init?.body ? JSON.parse(String(init.body)) : undefined,
    };
    asked.push(request);
    const { status = 200, headers, body } = answer(request);
    return new Response(JSON.stringify(body), { status, headers });
  };
});
afterEach(() => {
  globalThis.fetch = realFetch;
  mock.timers.reset();
});

test("reads, renames and deletes in a conversation without being given a server", async () => {
  mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  const row = { session_id: "s1", events: [], attachments: [], created_at: 1 };
  const session = {
    id: "s1", session_id: "s1", title: "Limits", created_at: 1, updated_at: 1, status: "completed",
    messages: [
      { ...row, id: 1, role: "user", content: "Why?", parent_message_id: null },
      { ...row, id: 2, role: "assistant", content: "So.", parent_message_id: 1 },
    ],
  };
  answer = ({ method }) => ({ body: method === "PATCH" ? { session: { ...session, title: "New" } }
    : method === "DELETE" ? { deleted: true, deleted_message_ids: [1, 2] } : session });
  const flow = createTurnFlow({
    language: () => "en", answerTimeoutMs: () => 180_000, onProblem() {}, onNotice() {},
  });
  const stop = flow.start();
  const open = () => flow.state.get().conversations.sessions.s1;
  await flow.reader.read("s1");
  assert.deepEqual(open().messages.map(({ content }) => content), ["Why?", "So."]);
  await flow.rename("New");
  assert.equal(open().sessionTitle, "New");
  await flow.deleteQuestion(1);
  assert.deepEqual(open().messages, []);
  assert.deepEqual(asked.map(({ method, path }) => `${method} ${path}`), [
    "GET /api/sessions/s1", "PATCH /api/sessions/s1", "DELETE /api/sessions/s1/messages/1",
  ]);
  stop();
});

test("says why a message was not put in the place of an unsent one", async () => {
  const replace = () => conversationServer.replaceSubmission("old", {
    type: "start_turn", protocol_version: "9.0", content: "Why?",
  });
  for (const [code, kind] of [
    ["conversation_changed", ConversationChangedError],
    ["attachment_unavailable", AttachmentsRefusedError],
  ] as const) {
    answer = () => ({ status: 409, body: { detail: { code } } });
    await assert.rejects(replace(), kind);
  }
  answer = () => ({ status: 500, body: {} });
  await assert.rejects(replace(), /Request failed: 500/);
  assert.deepEqual(asked[0].body, {
    original_submission_id: "old", request: { content: "Why?" },
  });
});

test("uncertain recovery never falls back to an older backend's editing route", async () => {
  answer = () => ({ status: 404, body: {} });
  await assert.rejects(conversationServer.replaceSubmission(
    "B", { protocol_version: "9.0", content: "kept", client_submission_id: "C" },
    undefined, { intent: "retry", predecessorId: "A" },
  ), /404/);
  assert.deepEqual(asked, [{
    method: "POST", path: "/api/sessions/submission-retry",
    body: { original_submission_id: "B", predecessor_submission_id: "A",
      request: { content: "kept", client_submission_id: "C" } },
  }]);
});

test("takes a server that cannot be asked for one that cannot replace a message", async () => {
  answer = () => ({ body: { submission_replacement: true } });
  assert.equal(await conversationServer.supportsSubmissionReplacement(), true);
  answer = () => ({ status: 503, body: {} });
  assert.equal(await conversationServer.supportsSubmissionReplacement(), false);
});

test("reads which tools the student has chosen", async () => {
  answer = () => ({ body: {
    tools: [{ name: "web_search", toggleable: true }], enabled_optional_tools: ["reason", 1],
  } });
  assert.deepEqual(await turnSettingsServer.readStudentTools(),
    { enabled: ["reason"], canSearchWeb: true });
  answer = () => ({ body: {
    tools: [{ name: "web_search", toggleable: true, available: false }],
  } });
  assert.deepEqual(await turnSettingsServer.readStudentTools(),
    { enabled: [], canSearchWeb: false });
  answer = () => ({ status: 500, body: {} });
  await assert.rejects(turnSettingsServer.readStudentTools(), { message: "Request failed: 500" });
});

test("asks again for the tools when the server cannot say yet which the student may use", async () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  answer = () => asked.length === 1
    ? { status: 503, headers: { "Retry-After": "1" }, body: {} }
    : { body: { enabled_optional_tools: ["reason"] } };
  const reading = turnSettingsServer.readStudentTools();
  await new Promise((resolve) => setImmediate(resolve));
  mock.timers.tick(1_200);
  assert.deepEqual((await reading).enabled, ["reason"]);
  assert.equal(asked.length, 2);
});

test("changes what a conversation in learning mode is for, or says why not", async () => {
  answer = () => ({ body: { session_id: "s/1", mode: "review" } });
  assert.equal(await turnSettingsServer.changeLearningMode("a b", "s/1", "review"), "review");
  assert.deepEqual(asked, [{
    method: "PUT", path: "/api/mastery-paths/topics/a%20b/sessions/s%2F1/mode",
    body: { mode: "review" },
  }]);
  answer = () => ({ status: 409, body: { detail: "There is no outline yet." } });
  await assert.rejects(turnSettingsServer.changeLearningMode("a", "s1", "study"),
    { message: "There is no outline yet." });
});
