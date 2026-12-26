// MIT-licensed project file (not derived from DeepTutor sources).
// A study hand-off must open the conversation and lesson the tutor named.
import assert from "node:assert/strict";
import { test } from "node:test";

import { studyLinkOf, studyLinksOf } from "../../core/turn/study-links";
import type { StreamEvent } from "../../core/turn/protocol";

const event = (payload: Record<string, unknown>): StreamEvent => ({
  type: "tool_result",
  timestamp: 0,
  content: "",
  source: "",
  stage: "",
  metadata: { tool_metadata: { mastery_handoff: payload } },
}) as StreamEvent;

test("an open lesson hand-off keeps its destination and clamps unusable counts", () => {
  assert.deepEqual(studyLinkOf(event({
    kind: "open",
    path_id: "path-1",
    session_id: "session/一",
    module_id: "lesson-2",
    session_messages: "3.8",
    due_reviews: -1,
    reason: "  Review this lesson  ",
  })), {
    kind: "open",
    path_id: "path-1",
    path_name: "",
    emoji: "",
    session_id: "session/一",
    session_title: "",
    session_messages: 3,
    session_updated_at: 0,
    session_awaiting: false,
    session_running: false,
    module_id: "lesson-2",
    module_name: "",
    opening_message: "",
    reason: "Review this lesson",
    due_reviews: 0,
    mastered: 0,
    objectives: 0,
  });
});

test("an incomplete open destination is discarded and repeated cards are shown once", () => {
  assert.equal(studyLinkOf(event({ kind: "open", path_id: "path-1" })), null);
  assert.deepEqual(studyLinksOf([
    event({ kind: "new", path_id: "path-1", module_id: "lesson-1" }),
    event({ kind: "new", path_id: "path-1", module_id: "lesson-1", reason: "Repeat" }),
    event({ kind: "new", path_id: "path-1", module_id: "lesson-2" }),
  ]).map(({ module_id }) => module_id), ["lesson-1", "lesson-2"]);
});
