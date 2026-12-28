// MIT-licensed project file (not derived from DeepTutor sources).
// Telling that academic affairs answered a turn, live and from a saved message.
import assert from "node:assert/strict";
import test from "node:test";

import { isAcademicEvent, storedAnsweredBy } from "../../core/turn/answered-by";
import type { StreamEvent } from "../../core/turn/protocol";

const event = (source: string): StreamEvent => ({
  type: "content", source, stage: "", content: "Your exam is on Monday.",
  session_id: "s1", turn_id: "t1", seq: 1, timestamp: 1, metadata: {},
});

test("a live event is academic only when academic affairs signed it", () => {
  assert.equal(isAcademicEvent(event("academic")), true);
  assert.equal(isAcademicEvent(event("chat")), false);
  assert.equal(isAcademicEvent(event("")), false);
});

test("a saved answer is academic only when its metadata says so", () => {
  assert.equal(storedAnsweredBy({ answered_by: "academic" }), "academic");
  assert.equal(storedAnsweredBy({ answered_by: "chat" }), undefined);
  assert.equal(storedAnsweredBy({}), undefined);
  assert.equal(storedAnsweredBy(undefined), undefined);
});
