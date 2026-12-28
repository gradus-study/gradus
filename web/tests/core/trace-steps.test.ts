// MIT-licensed project file (not derived from DeepTutor sources).
// Reading a call's kind and group, its answer text, and whether the turn's last round has ended.
import assert from "node:assert/strict";
import test from "node:test";

import type { StreamEvent } from "../../core/turn/protocol";
import {
  getTraceCallKind,
  getTraceGroup,
  getTraceMeta,
  hasSettledFinalRound,
  isChatLoopAnswerContent,
} from "../../core/turn/trace-steps";

let seq = 0;
function event(
  type: StreamEvent["type"],
  metadata?: Record<string, unknown>,
): StreamEvent {
  seq += 1;
  return {
    type, source: "chat", stage: "", content: "text",
    session_id: "s1", turn_id: "t1", seq, timestamp: seq, metadata,
  } as StreamEvent;
}
const roundDone = (role: string) =>
  event("progress", { trace_kind: "call_status", call_state: "complete", call_role: role });

test("an event without metadata has empty trace metadata", () => {
  assert.deepEqual(getTraceMeta(event("progress", { call_id: "c1", round: 2 })), { call_id: "c1", round: 2 });
  assert.deepEqual(getTraceMeta(event("progress")), {});
});

test("a call's kind and group come from the first event that names them", () => {
  const events = [
    event("progress", {}),
    event("tool_call", { call_kind: "rag", trace_group: "react_round" }),
    event("tool_result", { call_kind: "web_search", trace_group: "tool" }),
  ];

  assert.equal(getTraceCallKind(events), "rag");
  assert.equal(getTraceGroup(events), "react_round");
  assert.equal(getTraceCallKind([event("progress", {})]), "");
  assert.equal(getTraceGroup([]), "");
});

test("only text a chat-loop round writes is answer content", () => {
  assert.equal(isChatLoopAnswerContent(event("content", { call_kind: "agent_loop_round" })), true);
  assert.equal(isChatLoopAnswerContent(event("content", { call_kind: "llm_generation" })), false);
  assert.equal(isChatLoopAnswerContent(event("thinking", { call_kind: "agent_loop_round" })), false);
});

test("the turn has settled once its latest completed round is the one that called no tools", () => {
  assert.equal(hasSettledFinalRound([roundDone("tool_round"), roundDone("finish")]), true);
  assert.equal(
    hasSettledFinalRound([roundDone("finish"), event("content", {})]),
    true,
  );
});

test("a later round that did not finish replaces an earlier finished one", () => {
  assert.equal(hasSettledFinalRound([roundDone("finish"), roundDone("truncated")]), false);
});

test("no completed round, or a round still running, means the turn has not settled", () => {
  assert.equal(hasSettledFinalRound([]), false);
  assert.equal(
    hasSettledFinalRound([
      event("progress", { trace_kind: "call_status", call_state: "running", call_role: "finish" }),
    ]),
    false,
  );
});
