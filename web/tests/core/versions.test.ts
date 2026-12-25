// MIT-licensed project file (not derived from DeepTutor sources).
import assert from "node:assert/strict";
import { test } from "node:test";

import type { MessageItem, QueuedMessage } from "../../core/turn/conversation-state";
import { findQuestionsAgain } from "../../core/turn/versions";

const row = (
  id: number, role: "user" | "assistant", content: string, parentMessageId: number | null,
): MessageItem => ({ id, role, content, parentMessageId });

const behind = (id: number): QueuedMessage => ({
  id: `behind ${id}`, content: "Then?", send: ["Then?"], steerable: false, offeredTo: null,
  question: { id },
});

/** Two versions, and what was answered in them. */
const versions = (...answers: MessageItem[]) => [
  row(1, "user", "Why?", null), row(2, "assistant", "So.", 1),
  row(3, "user", "Why really?", null), row(4, "assistant", "Hm.", 3), ...answers,
];
const questionsAfter = (queued: QueuedMessage[], before: MessageItem[], after: MessageItem[]) =>
  findQuestionsAgain(queued, before, after).map(({ question }) => question?.id);

test("tells the same answer in two versions apart when neither had an id", () => {
  const before = versions(row(-1, "user", "Four", 2), row(-2, "user", "Four", 4));
  const after = versions(row(5, "user", "Four", 2), row(7, "user", "Four", 4));
  assert.deepEqual(questionsAfter([behind(-1), behind(-2)], before, after), [5, 7]);
});

test("does not take the same answer from another version for one that is not saved yet", () => {
  const before = versions(row(-2, "user", "Four", 4));
  const after = versions(row(5, "user", "Four", 2));
  assert.deepEqual(questionsAfter([behind(-2)], before, after), [-2]);
});

test("does not take an earlier answer for one that is not saved yet", () => {
  const before = versions(row(5, "user", "Four", 4), row(-2, "user", "Four", 4));
  const after = versions(row(5, "user", "Four", 4));
  assert.deepEqual(questionsAfter([behind(-2)], before, after), [-2]);
});
