// MIT-licensed project file (not derived from DeepTutor sources).
// Reusing unchanged conversation data across updates.
import assert from "node:assert/strict";
import test from "node:test";

import { keepSame } from "../../core/turn/keep-same";

test("unchanged nested conversation data keeps its references", () => {
  const before = { messages: [{ text: "Hello" }], settings: { language: "zh" } };
  const now = { messages: [{ text: "Hello" }], settings: { language: "zh" } };

  const result = keepSame(before, now);

  assert.equal(result, before);
  assert.equal(result.messages, before.messages);
  assert.equal(result.messages[0], before.messages[0]);
});

test("a changed answer replaces only its path and keeps the other message", () => {
  const first = { text: "Question" };
  const before = { messages: [first, { text: "Old answer" }] };
  const now = { messages: [{ text: "Question" }, { text: "New answer" }] };

  const result = keepSame(before, now);

  assert.notEqual(result, before);
  assert.equal(result.messages[0], first);
  assert.notEqual(result.messages[1], before.messages[1]);
  assert.equal(result.messages[1].text, "New answer");
});

test("a field that is gone does not come back from the earlier data", () => {
  assert.deepEqual(keepSame({ text: "Hello", error: "offline" }, { text: "Hello" }), { text: "Hello" });
});

test("objects with non-plain prototypes are treated as replacement values", () => {
  const before = { when: new Date(0) };
  const now = { when: new Date(0) };

  const result = keepSame(before, now);

  assert.notEqual(result, before);
  assert.equal(result.when, now.when);
});
