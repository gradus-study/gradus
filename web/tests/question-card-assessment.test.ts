// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { questionResultBadge } from "../lib/question-bank-answers";

const english = JSON.parse(
  readFileSync(path.resolve(process.cwd(), "locales/en/app.json"), "utf8"),
) as Record<string, string>;
const chinese = JSON.parse(
  readFileSync(path.resolve(process.cwd(), "locales/zh/app.json"), "utf8"),
) as Record<string, string>;

test("question cards distinguish partial and ungraded results", () => {
  for (const is_correct of [true, false]) {
    assert.equal(questionResultBadge({ result: "partial", is_correct }).label, "Partially Correct");
    assert.equal(questionResultBadge({ result: "ungraded", is_correct }).label, "Not Graded");
  }
  assert.equal(english["Partially Correct"], "Partially Correct");
  assert.equal(chinese["Partially Correct"], "部分正确");
  assert.equal(english["Not Graded"], "Not Graded");
  assert.equal(chinese["Not Graded"], "未评分");
  assert.equal(english["Focus Check"], "Focus Check");
  assert.equal(chinese["Focus Check"], "专注检测");
});

test("choice card pick label is translated in English and Chinese locales", () => {
  assert.equal(english["Your pick"], "Your pick");
  assert.equal(chinese["Your pick"], "你的选择");
});
