// Modified by the Gradus project, 2026.
import test from "node:test";
import assert from "node:assert/strict";

import { buildSidebarEntries } from "../lib/sidebar-entries";
import { organizeSessionTree } from "../lib/session-organization";
import type { SessionSummary } from "../lib/session-api";
import type { SessionPreferences } from "../lib/session-api";

let clock = 2000;

/** A root conversation, newest first as the server lists them. */
function session(
  id: string,
  preferences: SessionPreferences = {},
  extra: Partial<SessionSummary> = {},
): SessionSummary {
  clock -= 1;
  return {
    id,
    session_id: id,
    title: id,
    created_at: clock,
    updated_at: clock,
    message_count: 2,
    last_message: "",
    preferences,
    ...extra,
  };
}

function inTopic(id: string, pathId: string): SessionSummary {
  return session(id, {
    workspace_mode: "mastery_path",
    mastery_path_id: pathId,
  });
}

const TOPICS = [{ path_id: "langgraph", name: "LangGraph", emoji: "" }];

test("a group sits in the slot of the newest conversation inside it", () => {
  const entries = buildSidebarEntries({
    roots: [
      session("chat-new"),
      inTopic("study-new", "langgraph"),
      session("chat-old"),
      inTopic("study-old", "langgraph"),
    ],
    masteryTopics: TOPICS,
  });
  assert.deepEqual(
    entries.map((entry) => `${entry.kind}:${entry.id}`),
    ["session:chat-new", "group:langgraph", "session:chat-old"],
  );
});

test("conversations whose group label is gone are listed on their own", () => {
  const entries = buildSidebarEntries({
    roots: [inTopic("study", "langgraph"), inTopic("orphan", "missing-topic")],
    masteryTopics: TOPICS,
  });
  assert.deepEqual(
    entries.map((entry) => `${entry.kind}:${entry.id}`),
    ["group:langgraph", "session:orphan"],
  );
});

test("conversations remain visible when the topic index fails to load", () => {
  const entries = buildSidebarEntries({
    roots: [inTopic("study", "langgraph"), inTopic("orphan", "missing-topic")],
  });
  assert.deepEqual(
    entries.map((entry) => `${entry.kind}:${entry.id}`),
    ["session:study", "session:orphan"],
  );
});

test("a hand-dragged order moves a group above a conversation", () => {
  const roots = [
    session("chat-a"),
    session("chat-b"),
    inTopic("s", "langgraph"),
  ];
  const entries = buildSidebarEntries({
    roots,
    masteryTopics: TOPICS,
    manualOrder: ["langgraph", "chat-a", "chat-b"],
  });
  assert.deepEqual(
    entries.map((entry) => entry.id),
    ["langgraph", "chat-a", "chat-b"],
  );
});

test("an order stored before groups were draggable still applies", () => {
  // Orders saved by the previous sidebar hold conversation ids only. Those
  // conversations keep their arrangement; the groups stay where recency put
  // them rather than the whole order being discarded.
  const entries = buildSidebarEntries({
    roots: [
      session("chat-a"),
      inTopic("s", "langgraph"),
      session("chat-b"),
      session("chat-c"),
    ],
    masteryTopics: TOPICS,
    manualOrder: ["chat-c", "chat-a", "chat-b"],
  });
  assert.deepEqual(
    entries.map((entry) => entry.id),
    ["chat-c", "langgraph", "chat-a", "chat-b"],
  );
});

test("a streaming conversation outranks a newer idle one, pins outrank both", () => {
  const idle = session("idle");
  const running = session("running");
  const pinned = session("pinned", { pinned: true });
  const { roots } = organizeSessionTree(
    [idle, running, pinned],
    true,
    new Set(["running"]),
  );
  assert.deepEqual(
    roots.map((row) => row.session_id),
    ["pinned", "running", "idle"],
  );
});

test("a conversation stuck at running in the database does not float up", () => {
  // A turn that died without a terminal event leaves "running" behind forever.
  // Only the caller's live runtime lifts a row, so the dead one stays put.
  const fresh = session("fresh");
  const zombie = session("zombie", {}, { status: "running" });
  const { roots } = organizeSessionTree([fresh, zombie], true);
  assert.deepEqual(
    roots.map((row) => row.session_id),
    ["fresh", "zombie"],
  );
});

test("a streaming conversation carries its group to the top with it", () => {
  const chat = session("chat");
  const study = inTopic("study", "langgraph");
  const entries = buildSidebarEntries({
    roots: organizeSessionTree([chat, study], true, new Set(["study"])).roots,
    masteryTopics: TOPICS,
  });
  assert.deepEqual(
    entries.map((entry) => entry.id),
    ["langgraph", "chat"],
  );
});
