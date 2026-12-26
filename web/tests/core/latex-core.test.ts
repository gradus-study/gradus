// MIT-licensed project file (not derived from DeepTutor sources).
// Core LaTeX tests for display detection, fence conversion, and normalization.
import assert from "node:assert/strict";
import test from "node:test";

import {
  convertFlowFenceToMermaid,
  convertLatexDelimiters,
  convertSequenceFenceToMermaid,
  hasMarkdownMath,
  processLatexContent,
  processMarkdownContent,
} from "../../core/answer/latex";
import {
  hasBareLatexTrigger,
  hasInlineMathCandidate,
  isPlausibleMathBody,
  looksLikeDisplayMath,
  mapMarkdownProse,
  normalizeMathMarkup,
} from "../../core/answer/latex-normalize";

test("a formula beside Chinese prose is detected as math", () => {
  assert.equal(hasMarkdownMath("中文面积 $x^2$ 很重要。"), true);
});

test("a price and a code dollar do not select the rich math renderer", () => {
  assert.equal(hasMarkdownMath("价格 `$5`，另一个价钱 $10 today"), false);
});

test("an unfinished display opener selects math rendering while streaming", () => {
  assert.equal(hasMarkdownMath("答案正在写：$$"), true);
});

test("backslash inline delimiters become dollar delimiters beside Chinese text", () => {
  assert.equal(convertLatexDelimiters("中文 \\(x^2\\) 结束"), "中文 $x^2$ 结束");
});

test("fenced code keeps its delimiter examples unchanged", () => {
  const source = "```tex\n\\(x+y\\)\n```";
  assert.equal(convertLatexDelimiters(source), source);
});

test("processLatexContent renders an undelimited LaTeX command as inline math", () => {
  assert.equal(processLatexContent("结果为 \\frac{a}{b}。"), "结果为 $\\frac{a}{b}$。");
});

test("processMarkdownContent repairs a heading and retains an inline formula", () => {
  assert.equal(processMarkdownContent("#标题\n\n中文 $x$"), "# 标题\n\n中文 $x$");
});

test("flowchart conversion preserves branch labels on the source edge", () => {
  assert.equal(
    convertFlowFenceToMermaid("start=>start: Begin\ncheck=>condition: valid\nstart(yes)->check\ncheck->done"),
    "flowchart TD\n  start([Begin])\n  check{valid}\n  start -->|yes| check\n  check --> done",
  );
});

test("flowchart conversion ignores a layout hint instead of showing it as a branch", () => {
  assert.equal(
    convertFlowFenceToMermaid("start=>start: Begin\nwork=>operation: Work\nstart->work(right)->done"),
    "flowchart TD\n  start([Begin])\n  work[Work]\n  start --> work\n  work --> done",
  );
});

test("sequence conversion keeps message direction and combines note lines", () => {
  assert.equal(
    convertSequenceFenceToMermaid("A->B: request\nNote right of B: first line\nsecond line\nB-->A: reply"),
    "sequenceDiagram\n  A->>B: request\n  Note right of B: first line<br/>second line\n  B-->>A: reply",
  );
});

test("Markdown prose mapping leaves a fenced example byte-for-byte intact", () => {
  assert.equal(
    mapMarkdownProse("before\n```tex\n\\(x\\)\n```\nafter", (text) => text.toUpperCase()),
    "BEFORE\n```tex\n\\(x\\)\n```\nAFTER",
  );
});

test("math plausibility separates a short equation from currency prose", () => {
  assert.equal(isPlausibleMathBody("x + y", true), true);
  assert.equal(isPlausibleMathBody("5 and the value", false), false);
});

test("display delimiter recognition requires a formula rather than a bracketed citation", () => {
  assert.equal(looksLikeDisplayMath("x = 1"), true);
  assert.equal(looksLikeDisplayMath("1"), false);
});

test("bare LaTeX routing recognizes a fraction command", () => {
  assert.equal(hasBareLatexTrigger("由 \\frac{a}{b} 得到结果"), true);
});

test("inline candidate recognition accepts math attached to Chinese characters", () => {
  assert.equal(hasInlineMathCandidate("结果$x$成立"), true);
});

test("normalization leaves a half-written formula alone during streaming", () => {
  assert.equal(normalizeMathMarkup("计算 $\\frac{a}{"), "计算 $\\frac{a}{");
});
