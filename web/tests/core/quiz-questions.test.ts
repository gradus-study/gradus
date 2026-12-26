// MIT-licensed project file (not derived from DeepTutor sources).
// Live and saved quizzes both need stable question order and turn identity.
import assert from "node:assert/strict";
import { test } from "node:test";

import { quizOf } from "../../core/turn/quiz-questions";
import type { StreamEvent } from "../../core/turn/protocol";

const event = (type: string, turn_id: string, metadata: Record<string, unknown>): StreamEvent =>
  ({ type, turn_id, content: "", metadata }) as StreamEvent;

test("live quiz questions arrive in question order and a repeated id updates its row", () => {
  const quiz = quizOf({
    capability: "deep_question",
    events: [
      event("content", "turn-7", {
        call_kind: "quiz_question_emitted",
        question_index: 2,
        qa_pair: { question_id: "q2", question: "Second?", question_type: "short_answer" },
      }),
      event("content", "turn-7", {
        call_kind: "quiz_question_emitted",
        question_index: 1,
        qa_pair: { question_id: "q1", question: "\\u4e00?", question_type: "single_choice" },
      }),
      event("content", "turn-7", {
        call_kind: "quiz_question_emitted",
        question_index: 1,
        qa_pair: { question_id: "q1", question: "第一题？", question_type: "single_choice" },
      }),
    ],
  });

  assert.equal(quiz?.turnId, "turn-7");
  assert.deepEqual(quiz?.questions.map(({ question_id, question }) => [question_id, question]), [
    ["q1", "第一题？"],
    ["q2", "Second?"],
  ]);
});

test("a saved quiz uses the result event turn id even when an earlier event names another turn", () => {
  const quiz = quizOf({
    capability: "deep_question",
    events: [
      event("progress", "old-turn", {}),
      event("result", "saved-turn", {
        summary: { results: [{ qa_pair: { question_id: "q1", question: "Why?", correct_answer: "x = 4" } }] },
      }),
    ],
  });

  assert.equal(quiz?.turnId, "saved-turn");
  assert.equal(quiz?.questions[0].question, "Why?");
  assert.equal(quiz?.questions[0].correct_answer, "x = 4");
});
