// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Card titles follow what the card offers.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import { PRACTICE_CARD_KIND_LABEL, practiceCardKind } from "@/lib/practice-question-type";

test("choice cards are single or multiple by type", () => {
  const options = { A: "one", B: "two" };
  assert.equal(practiceCardKind("single_choice", options), "single");
  // The importer normalises multiple_choice/mcq to single_choice, and the
  // grader only grades multi_choice/multiple_select as multi-answer.
  assert.equal(practiceCardKind("multiple_choice", options), "single");
  assert.equal(practiceCardKind("mcq", options), "single");
  assert.equal(practiceCardKind("multi_choice", options), "multi");
  assert.equal(practiceCardKind("multiple_select", options), "multi");
  assert.equal(PRACTICE_CARD_KIND_LABEL.single, "Single choice");
  assert.equal(PRACTICE_CARD_KIND_LABEL.multi, "Multiple choice");
});

test("only real fill-in types earn the fill-in-the-blank title", () => {
  assert.equal(practiceCardKind("fill_in_blank"), "fill");
  assert.equal(practiceCardKind("fill_blank", {}), "fill");
  assert.equal(practiceCardKind("fill", null), "fill");
  assert.equal(practiceCardKind("cloze"), "fill");
  assert.equal(practiceCardKind("fill-in-the-blank"), "fill");
  assert.equal(PRACTICE_CARD_KIND_LABEL.fill, "Fill in the blank");
});

test("unknown free-text types keep a neutral title", () => {
  assert.equal(practiceCardKind("short_answer", {}), "question");
  assert.equal(practiceCardKind("essay"), "question");
  assert.equal(practiceCardKind("calculation", null), "question");
  assert.equal(practiceCardKind("", null), "question");
  assert.equal(practiceCardKind(undefined), "question");
  assert.equal(PRACTICE_CARD_KIND_LABEL.question, "Question");
});
