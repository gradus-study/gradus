// Modified by the Gradus project, 2026.
// Tests for question cards and their settled message placement.
import test from "node:test";
import assert from "node:assert/strict";
import { extractAskUserPayload } from "../core/turn/ask-user-card";
import { extractMessageSegments } from "../core/turn/message-segments";
import { decodeEscapedUnicodeForDisplay } from "@/core/answer/markdown-display";
import { askUserCard, event } from "./helpers/ask-user-segments-support";

test("ask_user card prompts decode dense non-ASCII unicode escapes (#973)", () => {
  const escaped =
    "\\u300c\\u6570\\u5236\\u8f6c\\u6362\\u300d\\u8fd8\\u6ca1\\u8fc7\\u5173";
  assert.equal(decodeEscapedUnicodeForDisplay(escaped), "「数制转换」还没过关");

  const card = extractAskUserPayload([
    event("tool_result", {
      tool_call_id: "call-1",
      tool_metadata: {
        ask_user: {
          intro: escaped,
          questions: [
            {
              id: "q1",
              prompt: escaped,
              header: "\\u6570\\u5236\\u8f6c\\u6362",
              options: [
                {
                  label: "A",
                  description: "\\u7ee7\\u7eed\\u7b54\\u9898",
                },
              ],
            },
          ],
        },
      },
    }),
  ]);

  assert.ok(card);
  assert.equal(card.payload.intro, "「数制转换」还没过关");
  assert.equal(card.payload.questions[0].prompt, "「数制转换」还没过关");
  assert.equal(card.payload.questions[0].header, "数制转换");
  assert.equal(card.payload.questions[0].options[0].description, "继续答题");
});

// A settled message keeps only a semantic preview of its trace (and the
// session endpoint serves the same preview on reload): no content events.
const previewCard = (toolCallId: string) =>
  event("tool_result", {
    tool_call_id: toolCallId,
    tool_metadata: {
      ask_user: {
        questions: [
          {
            id: "q1",
            prompt: "Which reducer keeps history?",
            options: [{ label: "A" }, { label: "B" }],
          },
        ],
      },
    },
  });

const masteryCard = (toolCallId: string) =>
  event("tool_result", {
    tool_call_id: toolCallId,
    tool_metadata: {
      mastery_question: {
        question_id: "q1",
        prompt: "Which reducer keeps history?",
        question_type: "choice",
        objective: { id: "kp1", name: "Reducers" },
        difficulty: "medium",
        attempt: 1,
        options: [
          { label: "A", body: "overwrite" },
          { label: "B", body: "accumulate" },
        ],
        allow_free_text: true,
      },
    },
  });

test("a posed mastery question is its own segment, not an ask_user card", () => {
  const answer = "Plain fields overwrite; reducers accumulate.\n\nLet's check:";
  const segments = extractMessageSegments(
    [
      event("tool_call", { tool_name: "mastery_quiz" }),
      masteryCard("call-1"),
      event("done", { status: "completed" }),
    ],
    answer,
  );

  // The `mastery_quiz` call carries no call_id of its own, so there is no row
  // to draw for it and the region it opened is dropped rather than left as an
  // empty gap.
  assert.deepEqual(
    segments.map((segment) => segment.kind),
    ["text", "mastery_question"],
  );
  // The whole settled answer lays out above the card that ended the turn.
  assert.equal(segments[0].kind === "text" && segments[0].text, answer);
  const card = segments[1];
  assert.equal(
    card.kind === "mastery_question" && card.question.objectiveName,
    "Reducers",
  );
});

test("a card's call keeps its row, but nothing else of that call does", () => {
  // Stopping to ask is a step, and the trace is where steps are recorded: with
  // the row suppressed, an answered exchange read as though the answers had
  // arrived on their own. What the row must not do is restate the card, so the
  // call's *result* — the payload the card is built from — stays out.
  const call = event(
    "tool_call",
    { call_id: "call-1", tool_call_id: "call-1", tool_name: "ask_user" },
    "ask_user",
  );
  const segments = extractMessageSegments([
    event(
      "content",
      { call_id: "r1", call_kind: "agent_loop_round" },
      "First, a question.",
    ),
    call,
    askUserCard("call-1"),
  ]);

  assert.deepEqual(
    segments.map((segment) => segment.kind),
    ["text", "trace", "ask_user"],
  );
  const trace = segments[1];
  assert.deepEqual(trace.kind === "trace" && trace.events, [call]);
});

test("a mastery card posed on the old ask_user channel still reads as one", () => {
  // History holds cards posed before mastery questions got their own key.
  const legacy = event("tool_result", {
    tool_call_id: "call-1",
    tool_metadata: {
      ask_user: {
        kind: "mastery_question",
        questions: [{ id: "q1", prompt: "Which reducer keeps history?" }],
        mastery_question: {
          question_id: "q1",
          prompt: "Which reducer keeps history?",
          question_type: "choice",
          objective: { id: "kp1", name: "Reducers" },
          attempt: 1,
          options: [{ label: "A", body: "overwrite" }],
        },
      },
    },
  });

  const segments = extractMessageSegments([legacy], "Check:");

  assert.deepEqual(
    segments.map((segment) => segment.kind),
    ["text", "mastery_question"],
  );
});

test("a resolved card splits the settled answer at its stamped offset", () => {
  const intro = "Two ways to read this.\n\n";
  const reply = "Since you picked B, here is why it holds.";
  const segments = extractMessageSegments(
    [
      previewCard("call-1"),
      event("progress", {
        ask_user_resolved: true,
        ask_user_tool_call_id: "call-1",
        answers: [{ questionId: "q1", text: "B" }],
        assistant_content_offset: intro.length,
      }),
      event("done", { status: "completed" }),
    ],
    intro + reply,
  );

  assert.deepEqual(
    segments.map((segment) => segment.kind),
    ["text", "ask_user", "text"],
  );
  assert.equal(segments[0].kind === "text" && segments[0].text, intro);
  assert.equal(
    segments[1].kind === "ask_user" && segments[1].data.resolved,
    true,
  );
  assert.equal(segments[2].kind === "text" && segments[2].text, reply);
});

test("an offset measured before the CJK repair still cuts at the paragraph", () => {
  // The stored text gained two spaces from the emphasis repair, so the
  // stamped offset now points two characters into the intro's last line.
  const intro = "这里有 **「两」** 种读法。\n\n";
  const reply = "你选了 B，原因如下。";
  const segments = extractMessageSegments(
    [
      previewCard("call-1"),
      event("progress", {
        ask_user_resolved: true,
        ask_user_tool_call_id: "call-1",
        assistant_content_offset: intro.length - 2,
      }),
    ],
    intro + reply,
  );

  assert.equal(segments[0].kind === "text" && segments[0].text, intro);
  assert.equal(segments[2].kind === "text" && segments[2].text, reply);
});

test("streamed content keeps precedence over the persisted answer", () => {
  const segments = extractMessageSegments(
    [
      event(
        "content",
        { call_id: "round-1", call_kind: "agent_loop_round" },
        "live text",
      ),
      askUserCard("call-1"),
    ],
    "persisted text",
  );

  assert.deepEqual(
    segments.map((segment) => segment.kind),
    ["text", "ask_user"],
  );
  assert.equal(segments[0].kind === "text" && segments[0].text, "live text");
});
