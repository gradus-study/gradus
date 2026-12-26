// MIT-licensed project file (not derived from DeepTutor sources).
// Core display tests for citation links, safe markup, streaming repair, and visible text.
import assert from "node:assert/strict";
import test from "node:test";

import {
  appendWithEmphasisRepair,
  citationHrefForId,
  decodeEscapedUnicodeForDisplay,
  escapeUnknownHtmlTagsForDisplay,
  hasVisibleMarkdownContent,
  markdownUrlTransform,
  normalizeMarkdownForDisplay,
  repairChineseEmphasis,
  splitCitationLabel,
  stripArtifactAnnotations,
} from "../../core/answer/markdown-display";

test("citation labels separate reference numbers from a trailing page locator", () => {
  assert.deepEqual(splitCitationLabel("1, 2, p. 8"), {
    ids: ["1", "2"],
    locator: "p. 8",
  });
});

test("a single research citation links to its matching reference anchor", () => {
  assert.equal(citationHrefForId("CIT-4-2"), "#ref-cit-4-2");
});

test("an unknown citation id falls back to the references section", () => {
  assert.equal(citationHrefForId("missing"), "#references");
});

test("unknown HTML-like tags are shown as text", () => {
  assert.equal(escapeUnknownHtmlTagsForDisplay("a <madeup>word</madeup>"), "a `<madeup>`word`</madeup>`");
});

test("escaped Unicode prose becomes readable while code remains literal", () => {
  assert.equal(
    decodeEscapedUnicodeForDisplay("答案：\\u6570\\u5b66\\u8f6c\\u6362，代码 `\\u6570`"),
    "答案：数学转换，代码 `\\u6570`",
  );
});

test("Chinese emphasis repair puts punctuation outside the bold text", () => {
  assert.equal(repairChineseEmphasis("中文**，重点**继续", "zh"), "中文 **，重点** 继续");
});

test("character-by-character emphasis repair finishes identically to whole-answer repair", () => {
  const raw = "中文**，重点**继续。\n下一句**！结论**。";
  let complete = "";
  let shown = "";
  for (const character of Array.from(raw)) {
    complete += character;
    shown = appendWithEmphasisRepair(shown, character, complete, "zh");
  }
  assert.equal(repairChineseEmphasis(complete, "zh"), "中文 **，重点** 继续。\n下一句 **！结论**。");
  assert.equal(shown, "中文 **，重点** 继续。\n下一句**！结论**。");
});

test("unsafe link destinations are discarded before the renderer opens them", () => {
  assert.equal(markdownUrlTransform("javascript:alert(1)"), "");
});

test("artifact annotations are removed without changing ordinary answer text", () => {
  assert.equal(
    stripArtifactAnnotations("完成了。\n[Generated artifacts: graph.pdf]\n"),
    "完成了。",
  );
});

test("empty placeholders have no visible Markdown content", () => {
  assert.equal(hasVisibleMarkdownContent("<details><summary></summary></details>"), false);
});

test("a long answer remains visible through its final sentence", () => {
  const tail = "最终结论。";
  const text = `${"说明。".repeat(5_000)}\n\n${tail}`;
  assert.equal(hasVisibleMarkdownContent(text), true);
  assert.equal(normalizeMarkdownForDisplay(text).endsWith(tail), true);
});
