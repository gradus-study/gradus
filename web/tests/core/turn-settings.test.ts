// MIT-licensed project file (not derived from DeepTutor sources).
// What a question is sent with when the core works it out, and not the interface.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  createSessionEntry, type MessageRequestSnapshot, type SendMessageOptions, type SessionEntry,
} from "../../core/turn/conversation-state";
import { composeTurnRequest, outgoingMessage } from "../../core/turn/turn-request";
import { createToolChoice } from "../../core/turn/turn-settings";
import { restoredFailedMessage } from "../../core/turn/unsent-message";
import type { StudentTools } from "../../core/turn/web-search";

const model = { profile_id: "p", model_id: "m" };
const learning = (over: Partial<SessionEntry> = {}) => ({
  ...createSessionEntry("draft", "en"), workspaceMode: "mastery_path" as const,
  llmSelection: model, knowledgeBases: ["Books"], masteryPathId: "path", ...over,
});
const compose = (
  session: SessionEntry, options: SendMessageOptions = {}, tools: string[] | null = null,
) => composeTurnRequest({
  message: outgoingMessage("Why?", undefined, undefined, undefined, options), session,
  language: "en", files: undefined, submissionId: "sub", newestSeenMessageId: undefined,
  own: { tools },
});

test("in learning mode the tutor follows the mode, and there is no model and no library", () => {
  for (const [mode, capability] of [
    ["outline", "mastery_path"], ["study", "tm_mastery"], ["review", "tm_mastery"],
    [null, "tm_mastery"],
  ] as const) {
    // What the last mode has left behind does not count.
    const { command, snapshot } = compose(
      learning({ masterySessionMode: mode, activeCapability: "tm_mastery" }));
    assert.deepEqual(
      [command.capability, command.llm_selection, command.knowledge_bases, command.tools,
        command.mastery_session_mode],
      [capability, null, [], null, mode]);
    assert.equal(snapshot.capability, capability);
  }
});

test("a normal research message sends resource reuse choices with its research config", () => {
  const config = {
    mode: "report",
    depth: "quick",
    _resource_reuse: {
      attachments: false, chat_history: false, my_agents: false,
      knowledge: true, persona: true, skills: true, mcp: true,
    },
    _persistent_knowledge_bases: ["Books"],
  };
  const session = {
    ...createSessionEntry("draft", "en"),
    activeCapability: "deep_research",
    llmSelection: model,
    knowledgeBases: ["Books"],
  };
  const { command, snapshot } = composeTurnRequest({
    message: outgoingMessage("Research synthetic signals", undefined, config),
    session,
    language: "en",
    files: undefined,
    submissionId: "research-sub",
    newestSeenMessageId: undefined,
  });

  assert.equal(command.capability, "deep_research");
  assert.deepEqual(command.config, config);
  assert.deepEqual(command.knowledge_bases, ["Books"]);
  assert.deepEqual(snapshot.config, config);
});

test("a message sent again keeps the tutor and the tools it had", () => {
  const { snapshot } = compose(learning({ masterySessionMode: "outline" }), {}, ["reason"]);
  const { command } = compose(
    learning({ masterySessionMode: "study" }), { requestSnapshotOverride: snapshot }, null);
  assert.deepEqual([command.capability, command.mastery_session_mode, command.tools],
    ["mastery_path", "outline", ["reason"]]);
});

test("a stored message sent again leaves its retired book references behind", () => {
  const { snapshot } = compose(learning());
  const stored = { ...snapshot, bookReferences: [{ book_id: "bk_1", page_ids: ["p1"] }] };
  const again = compose(learning(), { requestSnapshotOverride: stored });
  assert.ok(!("bookReferences" in again.snapshot));
  assert.ok(!("book_references" in again.command));
  assert.equal(again.snapshot.capability, snapshot.capability);
});

test("the course path goes out with the first message only", () => {
  assert.equal(compose(learning()).command.mastery_path_id, "path");
  assert.ok(!("mastery_path_id" in compose(learning({ sessionId: "s1" })).command));
});

test("without a list of tools the student's own choice stands, also once kept in the browser", () => {
  const session = createSessionEntry("draft", "en");
  const { command, snapshot } = compose(session);
  assert.equal(command.tools, null);
  const row = restoredFailedMessage({
    content: "Why?", capability: "", savedAt: 1, submissionId: "sub",
    requestSnapshot: JSON.parse(JSON.stringify(snapshot)),
  }, null);
  assert.equal(row.requestSnapshot?.enabledTools, null);
  // Without its request, as when it is reworded.
  const { submissionRequest: _request, ...again } = row.requestSnapshot as MessageRequestSnapshot;
  assert.equal(compose({ ...session, enabledTools: ["reason"] },
    { requestSnapshotOverride: again }, ["reason"]).command.tools, null);
});

const chosen = (enabled: string[], canSearchWeb = true): StudentTools => ({ enabled, canSearchWeb });
const settle = () => new Promise((resolve) => setImmediate(resolve));
/** With what the server says read already. */
async function choiceOf(read: () => Promise<StudentTools>) {
  const choice = createToolChoice({ readStudentTools: read });
  choice.refresh();
  await settle();
  return choice;
}

test("web search is on in a new conversation, and off once it was turned off", async () => {
  const { toolsFor } = await choiceOf(async () => chosen(["reason"]));
  const session = createSessionEntry("draft", "en");
  assert.deepEqual(toolsFor(session), ["reason", "web_search"]);
  assert.deepEqual(toolsFor({ ...session, webSearch: false }), ["reason"]);
  // One read from the server goes on as its last question was sent.
  const saved = createSessionEntry("s1", "en", "s1");
  assert.deepEqual(toolsFor({ ...saved, enabledTools: ["web_search"] }), ["reason", "web_search"]);
  assert.deepEqual(toolsFor(saved), ["reason"]);
});

test("off also holds against the student's own choice", async () => {
  const { toolsFor } = await choiceOf(async () => chosen(["web_search", "reason"]));
  assert.deepEqual(toolsFor({ ...createSessionEntry("draft", "en"), webSearch: false }), ["reason"]);
});

test("in learning mode the student's own choice stands, whatever the switch says", async () => {
  const { toolsFor } = await choiceOf(async () => chosen(["paper_search"]));
  for (const masterySessionMode of ["outline", "study", "review"]) {
    assert.equal(toolsFor(learning({ masterySessionMode })), null);
    assert.equal(toolsFor(learning({ masterySessionMode, webSearch: false })), null);
  }
});

test("where web search cannot be used, the student's own choice stands", async () => {
  const { toolsFor } = await choiceOf(async () => chosen(["reason"], false));
  assert.deepEqual(toolsFor(createSessionEntry("draft", "en")), ["reason"]);
});

test("until the choice is read the server looks it up, and off stays off", async () => {
  let answer: Promise<StudentTools> = Promise.reject(new Error("down"));
  const { toolsFor, refresh } = await choiceOf(() => answer);
  const on = createSessionEntry("draft", "en");
  const off = { ...on, webSearch: false };
  assert.deepEqual([toolsFor(on), toolsFor(off)], [null, []]);
  answer = Promise.resolve(chosen(["reason"]));
  refresh();
  await settle();
  // A choice that cannot be read again counts as it was.
  answer = Promise.reject(new Error("down"));
  refresh();
  await settle();
  assert.deepEqual([toolsFor(on), toolsFor(off)], [["reason", "web_search"], ["reason"]]);
});

test("an answer counts although a later question about it found nothing", async () => {
  const answers: { give: (tools: StudentTools) => void; fail: (error: Error) => void }[] = [];
  const { toolsFor, refresh } = createToolChoice({
    readStudentTools: () => new Promise((give, fail) => void answers.push({ give, fail })),
  });
  const session = { ...createSessionEntry("draft", "en"), webSearch: false };
  for (let round = 0; round < 3; round += 1) refresh();
  answers[2].fail(new Error("down"));
  answers[1].give(chosen(["reason"]));
  await settle();
  assert.deepEqual(toolsFor(session), ["reason"]);
  // But never an older one over a newer one.
  answers[0].give(chosen(["paper_search"]));
  await settle();
  assert.deepEqual(toolsFor(session), ["reason"]);
});

test("another account gets nothing of the last one's choice, not even one that comes late", async () => {
  let answer = (_: StudentTools) => {};
  const { toolsFor, refresh, reset } = await choiceOf(async () => chosen(["reason"]));
  const late = createToolChoice({
    readStudentTools: () => new Promise((resolve) => void (answer = resolve)),
  });
  const session = createSessionEntry("draft", "en");
  reset();
  assert.equal(toolsFor(session), null);
  refresh();
  late.refresh();
  late.reset();
  answer(chosen(["reason"]));
  await settle();
  assert.deepEqual(toolsFor(session), ["reason", "web_search"]);
  assert.equal(late.toolsFor(session), null);
});
