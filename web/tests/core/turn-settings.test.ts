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
      learning({ masterySessionMode: mode, activeCapability: "tm_mastery" }), {}, []);
    assert.deepEqual(
      [command.capability, command.llm_selection, command.knowledge_bases, command.tools,
        command.mastery_session_mode],
      [capability, null, [], [], mode]);
    assert.equal(snapshot.capability, capability);
  }
});

test("a message sent again keeps the tutor and the tools it had", () => {
  const { snapshot } = compose(learning({ masterySessionMode: "outline" }), {}, []);
  const { command } = compose(
    learning({ masterySessionMode: "study" }), { requestSnapshotOverride: snapshot }, null);
  assert.deepEqual([command.capability, command.mastery_session_mode, command.tools],
    ["mastery_path", "outline", []]);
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

test("web search is on in a new conversation, and off once it was turned off", async () => {
  const toolsFor = createToolChoice({ readStudentTools: async () => chosen(["reason"]) });
  const session = createSessionEntry("draft", "en");
  assert.deepEqual(await toolsFor(session), ["reason", "web_search"]);
  assert.deepEqual(await toolsFor({ ...session, webSearch: false }), ["reason"]);
  // One read from the server goes on as its last question was sent.
  const saved = createSessionEntry("s1", "en", "s1");
  assert.deepEqual(await toolsFor({ ...saved, enabledTools: ["web_search"] }),
    ["reason", "web_search"]);
  assert.deepEqual(await toolsFor(saved), ["reason"]);
});

test("off also holds against the student's own choice, and learning mode asks for nothing", async () => {
  let reads = 0;
  const toolsFor = createToolChoice({
    readStudentTools: async () => (reads += 1, chosen(["web_search", "reason"])),
  });
  assert.deepEqual(
    await toolsFor({ ...createSessionEntry("draft", "en"), webSearch: false }), ["reason"]);
  assert.deepEqual(await toolsFor(learning()), []);
  assert.equal(reads, 1);
});

test("where web search cannot be used, the student's own choice stands", async () => {
  const toolsFor = createToolChoice({ readStudentTools: async () => chosen(["reason"], false) });
  assert.deepEqual(await toolsFor(createSessionEntry("draft", "en")), ["reason"]);
});

test("when the choice cannot be read, the last one counts, and off stays off", async () => {
  let isDown = true;
  const toolsFor = createToolChoice({
    readStudentTools: async () => {
      if (isDown) throw new Error("down");
      return chosen(["reason"]);
    },
  });
  const on = createSessionEntry("draft", "en");
  const off = { ...on, webSearch: false };
  assert.deepEqual([await toolsFor(on), await toolsFor(off)], [null, []]);
  isDown = false;
  await toolsFor(on);
  isDown = true;
  assert.deepEqual([await toolsFor(on), await toolsFor(off)], [["reason", "web_search"], ["reason"]]);
});
