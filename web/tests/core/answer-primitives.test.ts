// MIT-licensed project file (not derived from DeepTutor sources).
// Core tests for standalone answer helpers and their student-visible results.
import assert from "node:assert/strict";
import test from "node:test";

import { mendDisplayMath } from "../../core/answer/broken-math";
import { isKnownLatexCommand, isMathTriggerCommand } from "../../core/answer/latex-commands";
import { MarkdownHeadingAnchor } from "../../core/answer/markdown-heading-anchor";
import { inlineMathEnds, mathSpanMatcher } from "../../core/answer/math-spans";
import { rehypeDirAuto } from "../../core/answer/rehype-dir-auto";
import { renderPresentationMath } from "../../core/answer/presentation/math";
import { protectedSpans } from "../../core/answer/presentation/protected-spans";
import { equationNumbers } from "../../core/answer/presentation/parse";

test("a malformed display opener is escaped without changing a literal code dollar", () => {
  assert.equal(mendDisplayMath("price `$5` and $$\nx^2\n\nnext"), "price `$5` and \\$\\$\nx^2\n\nnext");
});

test("a known fraction command is accepted as LaTeX", () => {
  assert.equal(isKnownLatexCommand("frac"), true);
});

test("a text command alone does not trigger formula wrapping", () => {
  assert.equal(isMathTriggerCommand("text"), false);
});

test("the Chinese references heading has the anchor that citations link to", () => {
  assert.equal(MarkdownHeadingAnchor.forHeading("参考文献"), "references");
});

test("a Chinese heading without an English alias remains addressable", () => {
  assert.equal(MarkdownHeadingAnchor.forHeading("中文标题"), "%E4%B8%AD%E6%96%87%E6%A0%87%E9%A2%98");
});

test("the inline math scanner ends a formula before a literal escaped dollar", () => {
  const ends = inlineMathEnds("$x$ and \\$5");
  assert.equal(ends[1], 2);
  assert.equal(ends[ends.length - 1], -1);
});

test("math span matching transforms inline and display formulas only", () => {
  const matcher = mathSpanMatcher({ tight: true });
  assert.equal(
    matcher[Symbol.replace]("$x$ and $$y$$", (span) => `[${span}]`),
    "[$x$] and [$$y$$]",
  );
});

test("right-to-left answer paragraphs receive automatic text direction", () => {
  const tree: {
    type: string;
    children: { type: string; tagName: string; children: { type: string; value: string }[]; properties?: Record<string, unknown> }[];
  } = {
    type: "root",
    children: [{ type: "element", tagName: "p", children: [{ type: "text", value: "مرحبا" }] }],
  };
  rehypeDirAuto()(tree);
  assert.equal(tree.children[0].properties?.dir, "auto");
});

test("invalid presentation math is omitted instead of exposing a technical error", () => {
  assert.equal(renderPresentationMath("\\unknowncommand"), undefined);
});

test("valid presentation math produces rendered KaTeX markup", () => {
  assert.match(renderPresentationMath("\\frac{1}{2}") ?? "", /class="katex"/);
});

test("protected spans restore literal code and formulas after a prose rewrite", () => {
  const { mask, restore } = protectedSpans("existing private-use text");
  const masked = mask("`code` and $x$");
  assert.notEqual(masked, "`code` and $x$");
  assert.equal(restore(`prefix ${masked}`), "prefix `code` and $x$");
});

test("equation numbers are collected from the current presentation answer", () => {
  assert.deepEqual([...equationNumbers("$$x^2 \\tag{7}$$")], ["7"]);
});
