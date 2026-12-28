// MIT-licensed project file (not derived from DeepTutor sources).
// Where a tool's own metadata sits on a stream event.
import assert from "node:assert/strict";
import test from "node:test";

import { toolMetadataOf } from "../../core/turn/needed-credential";
import type { StreamEvent } from "../../core/turn/protocol";

const event = (type: StreamEvent["type"], metadata: Record<string, unknown>): StreamEvent => ({
  type, source: "chat", stage: "", content: "",
  session_id: "s1", turn_id: "t1", seq: 1, timestamp: 1, metadata,
});

test("a tool result's own metadata is the record nested under tool_metadata", () => {
  const own = { setup_credential: { service: "search", settings_path: "/settings#search" } };

  assert.deepEqual(toolMetadataOf(event("tool_result", { call_id: "c1", tool_metadata: own })), own);
});

test("an event that is not a tool result, or a result without its own metadata, has none", () => {
  assert.equal(toolMetadataOf(event("tool_call", { tool_metadata: { ok: true } })), null);
  assert.equal(toolMetadataOf(event("tool_result", { setup_credential: { service: "search" } })), null);
});
