// MIT-licensed project file (not derived from DeepTutor sources).
// Message history can contain plain text and structured content from older turns.
import assert from "node:assert/strict";
import { test } from "node:test";

import { isSyntheticUserMessage, normalizeMessageContent, truncateText } from "../../core/turn/message-content";

test("a message with text and image parts remains readable in order", () => {
  assert.equal(normalizeMessageContent([
    { type: "text", text: "Look here" },
    { type: "image_url", url: "/image.png" },
    { type: "text", content: "Then this" },
  ]), "Look here [image] Then this");
});

test("empty history and synthetic quiz hand-offs do not look like student questions", () => {
  assert.equal(normalizeMessageContent(null), "");
  assert.equal(isSyntheticUserMessage({
    role: "user",
    content: "[Quiz Performance] correct: 3",
  }), true);
  assert.equal(isSyntheticUserMessage({ role: "user", content: "My quiz score was 3" }), false);
});

test("a long preview ends at the requested boundary and signals omitted text", () => {
  assert.equal(truncateText("abcdefgh", 5), "abcde…");
  assert.equal(truncateText("short", 5), "short");
});
