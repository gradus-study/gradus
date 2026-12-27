// Modified by the Gradus project, 2026.
// Covers settled trace events and answer card boundaries.
import assert from "node:assert/strict";
import test from "node:test";

import { settleMessageTrace } from "../../features/chat/trace/memory";
import { event } from "../helpers/trace-memory-support";

test("settling a message keeps its card and stamps where the answer was cut", () => {
  const card = event("tool_result", "", {
    call_id: "tool-1",
    tool_metadata: {
      ask_user: { questions: [{ id: "q1", prompt: "Pick one" }] },
    },
  });
  const settled = settleMessageTrace(
    [
      {
        ...event("content", "preamble ", {
          call_id: "round-1",
          call_kind: "agent_loop_round",
        }),
        seq: 1,
      },
      {
        ...event("progress", "", {
          call_id: "round-1",
          trace_kind: "call_status",
          call_state: "complete",
          call_role: "narration",
          answer_visible: true,
        }),
        seq: 2,
      },
      {
        ...event("content", "Two ways.\n\n", {
          call_id: "round-2",
          call_kind: "agent_loop_round",
        }),
        seq: 3,
      },
      { ...card, seq: 4 },
      {
        ...event("progress", "", {
          ask_user_resolved: true,
          ask_user_tool_call_id: "tool-1",
        }),
        seq: 5,
      },
      {
        ...event("content", "Because B.", {
          call_id: "round-3",
          call_kind: "agent_loop_round",
        }),
        seq: 6,
      },
      { ...event("done", "", { status: "completed" }), seq: 7 },
    ],
    "turn-1",
  );

  assert.deepEqual(
    settled.events.map((item) => item.type),
    ["tool_result", "progress", "done"],
  );
  // The commentary the turn opened with is answer text too, so the boundary
  // the card was cut at counts it.
  assert.equal(
    settled.events[1].metadata?.assistant_content_offset,
    "preamble Two ways.\n\n".length,
  );
  assert.deepEqual(settled.trace, {
    turn_id: "turn-1",
    total: 7,
    last_seq: 7,
    truncated: true,
    // Measured over the full stream, before the preview drops the events that
    // mark where the turn began — this fixture stamps every event at 1.
    started_at: 1,
    ended_at: 1,
  });
});
