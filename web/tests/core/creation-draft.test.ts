// MIT-licensed project file (not derived from DeepTutor sources).
// Saved creation proposals stay readable when older records omit optional fields.
import assert from "node:assert/strict";
import { test } from "node:test";

import { extractCreationDraft } from "../../core/turn/creation-draft";
import type { StreamEvent } from "../../core/turn/protocol";

const event = (draft: unknown): StreamEvent => ({
  type: "tool_result",
  timestamp: 0,
  content: "",
  source: "",
  stage: "",
  metadata: { tool_metadata: { creation_draft: draft } },
}) as StreamEvent;

test("an older saved proposal opens with defaults for fields it never stored", () => {
  assert.deepEqual(extractCreationDraft([
    event({ draft_id: "a".repeat(32), kind: "skill", name: "Algebra helper" }),
  ]), {
    draft_id: "a".repeat(32),
    owner_id: "",
    kind: "skill",
    session_id: "",
    name: "Algebra helper",
    description: "",
    content: "",
    tags: [],
    references: [],
    status: "pending",
    created_name: "",
    replaced: false,
    created_at: "",
    approved_at: null,
    version: 1,
  });
});

test("a malformed later proposal does not replace the last readable one", () => {
  const draft = { draft_id: "b".repeat(32), kind: "persona", name: "Study partner" };
  assert.equal(extractCreationDraft([event(draft), event({ ...draft, kind: "unknown", name: "Broken" })])?.name,
    "Study partner");
});
