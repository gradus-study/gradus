import { Text } from "@codemirror/state";
import remarkMath from "remark-math";
import remarkParse from "remark-parse";
import { unified } from "unified";
import { describe, expect, it } from "vitest";

import { findMathRanges } from "@/lib/editor/mathRanges";
import { normalizeMathMarkup } from "@/core/answer/latex-normalize";

/**
 * The editor's maths detection against the renderer's.
 *
 * The preview renders Markdown through `normalizeMathMarkup()` (which turns
 * what a model writes into what remark-math can read) and then remark-math.
 * The composer shows the same document live, so the two must agree about which
 * dollar signs are delimiters. Each case below runs both pipelines and
 * compares the formulas they found, in order.
 */

const processor = unified().use(remarkParse).use(remarkMath);

interface FoundMath {
  value: string;
  display: boolean;
}

function editorMath(markdown: string): FoundMath[] {
  // `Text.of` splits on the newlines we already have, so offsets in the
  // editor's ranges are offsets in `markdown`.
  const doc = Text.of(markdown.split("\n"));
  return findMathRanges(doc).map((range) => ({
    value: markdown.slice(range.contentFrom, range.contentTo).trim(),
    display: range.display,
  }));
}

function rendererMath(markdown: string): FoundMath[] {
  const tree = processor.parse(normalizeMathMarkup(markdown));
  const found: FoundMath[] = [];

  const visit = (node: unknown): void => {
    if (!node || typeof node !== "object") return;
    const typed = node as {
      type?: string;
      value?: unknown;
      children?: unknown[];
    };
    if (typed.type === "inlineMath" && typeof typed.value === "string") {
      found.push({ value: typed.value, display: false });
    } else if (typed.type === "math" && typeof typed.value === "string") {
      found.push({ value: typed.value, display: true });
    }
    for (const child of typed.children ?? []) visit(child);
  };

  visit(tree);
  return found;
}

const SAMPLES: readonly string[] = [
  "$x^2$",
  "行内 $x^2 + y^2 = z^2$ 结束",
  "$\\frac{a+b}{c}$ 和 $\\sqrt{x}$",
  "$\\alpha, \\beta, \\gamma$",
  "价格 $5 和 $10 都保持文本",
  "cost $5 and $10 total",
  "$5$ 是美元金额",
  "\\$x$ 是转义后的字面量",
  "￥x￥ 是全角符号",
  "a $ x $ b",
  "a $x $ b",
  "a $ x$ b",
  "a $$x$$ b",
  "$a$b$ c",
  "未闭合 $x",
  "$100 元",
  "中文公式 $速度 = 路程 / 时间$ 测试",
  "$E=mc^2$。",
  "$$\n\\frac{1}{2}\n$$",
  "$$\n\\int_{0}^{1} x^{2} \\, dx = \\frac{1}{3}\n$$",
  "$$x$$",
  "$$\n\\begin{aligned}\na &= b \\\\\nc &= d\n\\end{aligned}\n$$",
  "$$\n第一行\n第二行\n$$\n\n行内 $y$",
  "```\n$x$\n```",
  "~~~text\n$y$\n~~~\n\n行内 $z$",
];

describe("editor math ranges match the remark-math renderer", () => {
  it.each(SAMPLES)("%j", (markdown) => {
    expect(editorMath(markdown)).toEqual(rendererMath(markdown));
  });

  it("keeps currency as text rather than swallowing both dollars", () => {
    expect(editorMath("$5 和 $10")).toEqual([]);
    expect(rendererMath("$5 和 $10")).toEqual([]);
  });

  it("reports ranges that cover the delimiters", () => {
    const [range] = findMathRanges(Text.of(["a $x$ b"]));
    expect(range).toMatchObject({
      from: 2,
      to: 5,
      contentFrom: 3,
      contentTo: 4,
      display: false,
    });
  });

  it("leaves backticked formulas to the live-preview plugin", () => {
    // `codemirror-live-markdown`'s mathPlugin renders `` `$x$` `` (a code span
    // with dollars inside) as maths, which is also what the renderer's
    // `backtickedLatex` unwrapping does. The scanner skips code spans so the
    // two features never draw the same formula twice.
    expect(editorMath("`$x$`")).toEqual([]);
    expect(rendererMath("`$x$`")).toEqual([{ value: "x", display: false }]);
  });
});
