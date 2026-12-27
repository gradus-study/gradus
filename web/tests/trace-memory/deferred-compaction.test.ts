// Modified by the Gradus project, 2026.
// Covers which completed trace is retained, compacted, or skipped.
import assert from "node:assert/strict";
import test from "node:test";

import type { StreamEvent } from "../../features/chat/model/protocol";
import { traceSettleAction } from "../../features/chat/trace/memory";
import { event } from "../helpers/trace-memory-support";

/* ------------------------------------------------------------------ */
/*  Deferred compaction                                                */
/* ------------------------------------------------------------------ */

const assistant = (
  id: number,
  events: StreamEvent[],
  trace?: Record<string, unknown>,
) => ({ id, role: "assistant", events, ...(trace ? { trace } : {}) });

test("the turn that just finished keeps the events it streamed", () => {
  // Trading them for a preview here is what made opening a just-finished
  // trace blank out its reasoning, hitch on a fetch, and then repaint.
  assert.equal(
    traceSettleAction(assistant(7, [event("thinking", "…")]), 7),
    "keep",
  );
});

test("the turn before it is the one compacted instead", () => {
  // Still holding everything it streamed (events.length >= total), and no
  // longer the turn being looked at.
  assert.equal(
    traceSettleAction(
      assistant(5, [event("thinking", "…"), event("done")], {
        turn_id: "t5",
        total: 2,
      }),
      7,
    ),
    "compact",
  );
});

test("a turn already down to its preview is left alone", () => {
  // Its list is shorter than the stream it came from, so there is nothing
  // left to compact and re-settling would only churn the message.
  assert.equal(
    traceSettleAction(assistant(5, [event("done")], { turn_id: "t5", total: 9 }), 7),
    "skip",
  );
});

test("nothing is compacted on the strength of a message with no turn", () => {
  assert.equal(traceSettleAction(assistant(5, [event("done")]), 7), "skip");
  assert.equal(
    traceSettleAction({ id: 6, role: "user", events: [] }, 7),
    "skip",
  );
});
