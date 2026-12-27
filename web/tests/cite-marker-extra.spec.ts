// MIT-licensed project file (not derived from DeepTutor sources).
/** Citation marker edge cases. */
import { describe, expect, it } from "vitest";

import { markdownHeadingId } from "@/components/common/markdown-renderer-core";
import { processMarkdownContent } from "@/core/answer/latex";
import {
  normalizeMarkdownForDisplay as norm,
  splitCitationLabel,
} from "@/core/answer/markdown-display";

const TAIL = "\n\n### 参考与引用\n[1] 甲书。\n[2] 乙书。";
const L = (inner: string) => `[${inner}](#references "citation")`;

describe("citation marker edge cases", () => {
  it("1 images and reference-style links are untouched", () => {
    for (const s of ["![1](img.png)", "[see][1]", "![a][1]"]) {
      expect(norm(`x ${s} y${TAIL}`)).toBe(`x ${s} y${TAIL}`);
    }
  });

  it("2 link-like targets keep the original link", () => {
    for (const t of [
      "paper.pdf",
      "docs/a.md",
      "<http://x>",
      "attachment:x.png",
      'rel "title"',
    ]) {
      const input = `见[1](${t})。${TAIL}`;
      if (t.startsWith("<")) {
        // An earlier (pre-existing) step wraps the autolink in backticks; the
        // citation pass must still not turn the label into a chip.
        expect(norm(input)).not.toContain("#references");
        continue;
      }
      expect(norm(input)).toBe(input);
    }
  });

  it("2 locator-like and plain parentheticals stay citations", () => {
    expect(norm("见[2](p.3)。" + TAIL)).toBe(`见${L("2")}(p.3)。` + TAIL);
    expect(norm("见[2](pp.3–4)。" + TAIL)).toBe(`见${L("2")}(pp.3–4)。` + TAIL);
    expect(norm("见[2](§2.3)。" + TAIL)).toBe(`见${L("2")}(§2.3)。` + TAIL);
    expect(norm("见[2](第三节)。" + TAIL)).toBe(`见${L("2")}(第三节)。` + TAIL);
    expect(norm("见[2](见 §3)。" + TAIL)).toBe(`见${L("2")}(见 §3)。` + TAIL);
  });

  it("3 extended locator forms", () => {
    for (const loc of [
      "图2",
      "表2-3",
      "式2.1",
      "图 4",
      "§ 2.3",
      "Thm3.4",
      "Thm. 3.4",
      "Theorem 3.4",
      "第3章",
      "第2节",
      "p. 45",
      "Ch. 3",
    ]) {
      expect(norm(`见[1, ${loc}]。` + TAIL)).toBe(`见${L(`1, ${loc}`)}。` + TAIL);
    }
    expect(norm("见[1,2, 图4]。" + TAIL)).toBe(`见${L("1,2, 图4")}。` + TAIL);
  });

  it("3 free-text locators stay plain", () => {
    const input = "见[1, 第三段]。" + TAIL;
    expect(norm(input)).toBe(input);
  });

  it("4 reference headings get the id references", () => {
    for (const h of ["参考与引用", "参考文献", "参考资料", "References"]) {
      expect(markdownHeadingId(h)).toBe("references");
    }
    expect(markdownHeadingId("Other Heading")).toBe("other-heading");
  });

  it("4 mixed headings keep their historical ASCII anchor", () => {
    // The old slug dropped non-ASCII characters but kept the Latin words.
    // Percent-encoding the whole title broke every anchor readers had saved.
    expect(markdownHeadingId("第1章 Overview")).toBe("1-overview");
    expect(markdownHeadingId("C++ 入门 · Part 2")).toBe("c-part-2");
    // A heading with no ASCII word characters still needs a distinct,
    // lossless anchor.
    expect(markdownHeadingId("纯中文标题")).toBe(
      encodeURIComponent("纯中文标题"),
    );
  });

  it("4 the generated table of contents uses the heading's anchor", () => {
    const toc = processMarkdownContent(
      "[TOCM]\n\n## 第1章 Overview\n\n## 纯中文标题\n\n## 参考文献",
    );
    expect(toc).toContain("- [第1章 Overview](#1-overview)");
    expect(toc).toContain(
      `- [纯中文标题](#${encodeURIComponent("纯中文标题")})`,
    );
    expect(toc).toContain("- [参考文献](#references)");
  });

  it("5 chip label splits ids from a trailing locator", () => {
    expect(splitCitationLabel("2, §2.3")).toEqual({ ids: ["2"], locator: "§2.3" });
    expect(splitCitationLabel("1, 2")).toEqual({ ids: ["1", "2"], locator: "" });
    expect(splitCitationLabel("1, 2, 图4")).toEqual({
      ids: ["1", "2"],
      locator: "图4",
    });
    expect(splitCitationLabel("web-1")).toEqual({ ids: ["web-1"], locator: "" });
  });

  it("6 unclosed paren runs are bounded and left unchanged", () => {
    const input = "见[1](" + "x".repeat(50000) + TAIL;
    expect(norm(input)).toBe(input);
    const many = "[1](".repeat(5000) + TAIL;
    const t0 = Date.now();
    norm(many);
    expect(Date.now() - t0).toBeLessThan(2000);
  });

  it("7 indented and blockquoted definitions are untouched", () => {
    for (const d of ["   [1]: http://a", "> [1]: http://a", "> > [2]: http://a"]) {
      const input = `正文。\n${d}${TAIL}`;
      expect(norm(input)).toBe(input);
    }
  });
});
