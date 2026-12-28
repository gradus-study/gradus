// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Citation marker linkification in normalizeMarkdownForDisplay.
 *
 * Gates through the exported pure function normalizeMarkdownForDisplay (no new export is needed).
 * A citation marker linkifies to `#references` with its locator kept in the link text (chip "2, §2.3").
 * Reference section recognised: "## References|参考文献|参考资料" (existing) and "参考与引用" at ##, ###, ####.
 * Rule for text WITHOUT a reference section: output is byte-identical to the current behaviour.
 * Rule for text WITH a reference section: a numeric marker links only when every member has an entry `[N] `
 * (or `<strong>[N]</strong>`) in that section; otherwise the whole group stays plain text.
 */
import { describe, expect, it } from "vitest";

import { normalizeMarkdownForDisplay } from "@/core/answer/markdown-display";

const REF_TAIL = "\n\n### 参考与引用\n[1] 甲书。\n[2] 乙书。";

describe("markers with locators, bold, colon, paren", () => {
  it("V01 bare marker links to a matching tail entry", () => {
    expect(normalizeMarkdownForDisplay("结论成立[2]。" + REF_TAIL)).toBe(
      '结论成立[2](#references "citation")。' + REF_TAIL,
    );
  });

  it("V02 section locator is kept in the chip text", () => {
    expect(normalizeMarkdownForDisplay("见[2, §2.3]。" + REF_TAIL)).toBe(
      '见[2, §2.3](#references "citation")。' + REF_TAIL,
    );
  });

  it("V03 page locator is kept in the chip text", () => {
    expect(normalizeMarkdownForDisplay("定义见[2, p.45]。" + REF_TAIL)).toBe(
      '定义见[2, p.45](#references "citation")。' + REF_TAIL,
    );
  });

  it("V04 theorem and chapter locators from the teaching validator are linkified", () => {
    expect(
      normalizeMarkdownForDisplay("由[1, Thm 3.4]与[2, Ch.3]可知。" + REF_TAIL),
    ).toBe(
      '由[1, Thm 3.4](#references "citation")与[2, Ch.3](#references "citation")可知。' +
        REF_TAIL,
    );
  });

  it("V05 marker directly after bold text is linkified", () => {
    expect(normalizeMarkdownForDisplay("**术语**[2]的含义。" + REF_TAIL)).toBe(
      '**术语**[2](#references "citation")的含义。' + REF_TAIL,
    );
  });

  it("V06 marker followed by an ASCII colon is linkified", () => {
    expect(normalizeMarkdownForDisplay("结论[2]: 成立。" + REF_TAIL)).toBe(
      '结论[2](#references "citation"): 成立。' + REF_TAIL,
    );
  });

  it("V07 marker followed by an ASCII paren that is not a URL is linkified", () => {
    expect(normalizeMarkdownForDisplay("见[2](第三节)。" + REF_TAIL)).toBe(
      '见[2](#references "citation")(第三节)。' + REF_TAIL,
    );
  });

  it("V08 a multi-number group keeps its distinct members", () => {
    expect(normalizeMarkdownForDisplay("见[1, 2]。" + REF_TAIL)).toBe(
      '见[1, 2](#references "citation")。' + REF_TAIL,
    );
  });
});

describe("reference section recognition", () => {
  it.each(["##", "###", "####"])(
    "V09 %s 参考与引用 is a reference section",
    (hashes) => {
      const tail = `\n\n${hashes} 参考与引用\n[1] 甲书。`;
      expect(normalizeMarkdownForDisplay("正文[1]。" + tail)).toBe(
        '正文[1](#references "citation")。' + tail,
      );
    },
  );

  it("V10 existing ## 参考文献 heading still works", () => {
    const tail = "\n\n## 参考文献\n[1] 甲书。";
    expect(normalizeMarkdownForDisplay("正文[1]。" + tail)).toBe(
      '正文[1](#references "citation")。' + tail,
    );
  });
});

describe("text without a reference section keeps current behaviour", () => {
  it("V11 bare marker without references is still linkified (existing behaviour)", () => {
    expect(normalizeMarkdownForDisplay("Reference [1].")).toBe(
      'Reference [1](#references "citation").',
    );
  });

  it("V12 bold-adjacent marker without references is unchanged", () => {
    expect(normalizeMarkdownForDisplay("**术语**[2]的含义。")).toBe(
      "**术语**[2]的含义。",
    );
  });

  it("V13 locator marker without references is unchanged", () => {
    expect(normalizeMarkdownForDisplay("见[2, §2.3]。")).toBe("见[2, §2.3]。");
  });
});

describe("numbers without a matching entry stay plain", () => {
  it("V14 marker with no matching entry is unchanged", () => {
    const input = "正文[9]。\n\n### 参考与引用\n[1] 甲书。";
    expect(normalizeMarkdownForDisplay(input)).toBe(input);
  });

  it("V15 group with one missing member is unchanged as a whole", () => {
    const input = "见[1, 9]。\n\n### 参考与引用\n[1] 甲书。";
    expect(normalizeMarkdownForDisplay(input)).toBe(input);
  });
});

describe("code, links, footnotes stay untouched", () => {
  it("V16 fenced code is untouched while prose is linkified", () => {
    const input =
      "```\nv = a[2]; x[1, §2.3]\n```\n\n正文[1]。\n\n### 参考与引用\n[1] 甲书。";
    expect(normalizeMarkdownForDisplay(input)).toBe(
      '```\nv = a[2]; x[1, §2.3]\n```\n\n正文[1](#references "citation")。\n\n### 参考与引用\n[1] 甲书。',
    );
  });

  it("V17 numeric markers inside inline code stay code", () => {
    const input = "用 `a[2]` 与 `[1]` 表示。\n\n### 参考与引用\n[1] 甲书。\n[2] 乙书。";
    expect(normalizeMarkdownForDisplay(input)).toBe(input);
  });

  it("V18 markdown links are untouched", () => {
    const input =
      "详见[链接](https://example.com)与[2](https://example.com/x)。\n\n### 参考与引用\n[2] 乙书。";
    expect(normalizeMarkdownForDisplay(input)).toBe(input);
  });

  it("V19 footnote syntax is untouched", () => {
    const input = "脚注[^1]。\n\n### 参考与引用\n[1] 甲书。";
    expect(normalizeMarkdownForDisplay(input)).toBe(input);
  });

  it("V20 a reference definition at line start is untouched", () => {
    const input =
      '正文[2]。\n[2]: https://example.com\n\n### 参考与引用\n[2] 乙书。';
    expect(normalizeMarkdownForDisplay(input)).toBe(
      '正文[2](#references "citation")。\n[2]: https://example.com\n\n### 参考与引用\n[2] 乙书。',
    );
  });
});
