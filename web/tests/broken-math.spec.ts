// MIT-licensed project file (not derived from DeepTutor sources).
import katex from "katex";
import remarkMath from "remark-math";
import remarkParse from "remark-parse";
import { unified } from "unified";
import { visit } from "unist-util-visit";
import { describe, expect, it } from "vitest";

import { mendDisplayMath } from "@/core/answer/broken-math";
import { processMarkdownContent } from "@/core/answer/latex";

/** What the reader gets as formulas, in order; one that KaTeX cannot draw begins with `!`. */
function formulas(markdown: string): string[] {
  const found: string[] = [];
  visit(unified().use(remarkParse).use(remarkMath).parse(processMarkdownContent(markdown)), (node) => {
    if (node.type !== "math" && node.type !== "inlineMath") return;
    const { value } = node as unknown as { value: string };
    try {
      katex.renderToString(value, { throwOnError: true, strict: false });
      found.push(value);
    } catch {
      found.push(`!${value}`);
    }
  });
  return found;
}

const BEFORE = "先看 $x_1$：\n\n$$b_2=\\frac{1}{2}$$\n\n";
const AFTER = "\n\n所以 $x_3$ 成立。\n$$c_4=\\frac{1}{4}$$\n其中 $x_5$ 是常数：\n\n$$\nd_6=\\sqrt{6}\n$$\n\n最后是 $x_7$。\n";
const AROUND = [["x_1", "b_2=\\frac{1}{2}"],
  ["x_3", "c_4=\\frac{1}{4}", "x_5", "d_6=\\sqrt{6}", "x_7"]];

/** The broken formula, and what the reader gets of it. In a sentence nobody can tell where it was
 *  meant to begin or end: there it is what formulas without any delimiter get. */
const BROKEN: [what: string, markdown: string, shown: string[]][] = [
  ["one more in the middle, inside a fraction",
    "$$\\lim_{x\\to0}\\frac{\\cos x}{x^4}=\\frac1{24$$=\\frac{1}{24}-\\frac18=-\\frac{1}{12};$$",
    ["!\\lim_{x\\to0}\\frac{\\cos x}{x^4}=\\frac1{24=\\frac{1}{24}-\\frac18=-\\frac{1}{12};"]],
  ["one more in the middle", "$$a=\\frac12$$=b_1$$", ["a=\\frac12=b_1"]],
  ["no end", "$$a=\\frac12", ["a=\\frac12"]],
  ["no end, several lines", "$$\\begin{aligned}\na&=1\\\\\nb&=2\n\\end{aligned}",
    ["\\begin{aligned}\na&=1\\\\\nb&=2\n\\end{aligned}"]],
  ["no end, with its beginning on its own line", "$$\na=\\frac12", ["a=\\frac12"]],
  ["no beginning", "a=\\frac12$$", ["a=\\frac12"]],
  ["no beginning, with its end on its own line", "a=\\frac12\n$$", ["\\frac12"]],
  ["no end, in a sentence", "由此 $$a=\\frac12 得到结论", ["\\frac12"]],
  ["one alone", "$$", []],
  ["no end, right above words", "$$\na=\\frac12\n因此 $x_0$ 也成立", ["a=\\frac12", "x_0"]],
  ["no end, in a list", "- 第一：\n  $$a=\\frac12\n- 第二", ["a=\\frac12"]],
  ["no end, in a quote", "> $$a=\\frac12\n> 引文", ["a=\\frac12"]],
];

describe("a broken formula", () => {
  it.each(BROKEN)("leaves the ones around it alone: %s", (_what, broken, shown) => {
    expect(formulas(BEFORE + broken + AFTER)).toEqual([...AROUND[0], ...shown, ...AROUND[1]]);
  });

  it.each(BROKEN.slice(0, 3))("also right above the next one: %s", (_what, broken, shown) => {
    expect(formulas(`${broken}\n$$c_4=1$$\n$$d_5=2$$\n\n因此 $x_6$。\n`))
      .toEqual([...shown, "c_4=1", "d_5=2", "x_6"]);
  });

  it("leaves the last line of an answer alone, which has no line break after it", () => {
    expect(formulas("$$\na=\\frac12\n\n所以 $x_0$ 是一半。")).toEqual(["a=\\frac12", "x_0"]);
    expect(formulas("$$\na=\\frac12\n所以 $x_0$ 是一半。")).toEqual(["a=\\frac12", "x_0"]);
  });

  it("is told from a price or a lone dollar in the words", () => {
    for (const words of ["共 $5 元", "$x_2 没有结束", "$a+b", "这里 $x_2 和 $y$ 与 $z"]) {
      const found = formulas(BEFORE + words + AFTER);
      expect(found.slice(0, 2)).toEqual(AROUND[0]);
      expect(found.slice(-5)).toEqual(AROUND[1]);
    }
    // In the same paragraph.
    expect(formulas("设 $x_2 没有结束\n其中 $x_3$ 和 $x_4$ 是常数\n以及 $x_5$"))
      .toEqual(["x_3", "x_4", "x_5"]);
  });

  it.each(BROKEN)("does not move what is there while more is written: %s", (_what, broken) => {
    const text = BEFORE + broken + AFTER;
    const end = BEFORE.length + broken.length;
    // Each formula is there as soon as its line is written, and stays.
    const whole = AROUND[1].map((formula) => {
      const at = text.indexOf(formula, end) + formula.length;
      const from = text.indexOf("\n", at + 3);
      return { formula, from: from < 0 ? Infinity : from + 1 };
    });
    for (let length = BEFORE.length; length <= text.length; length += 1) {
      const found = formulas(text.slice(0, length));
      expect(found.slice(0, 2)).toEqual(AROUND[0]);
      for (const { formula, from } of whole) {
        if (length >= from) expect(found, text.slice(0, length)).toContain(formula);
      }
    }
  });
});

const RIGHT = [
  BEFORE + AFTER,
  "$$a=1$$ 和 $$b=2$$ 都对，$$c\n=3$$ 也对\n",
  "$$\\begin{aligned}\na &= b \\\\\n\nc &= d\n\\end{aligned}$$\n",
  "$$\na = b\n\nc = d\n$$\n\n文字\n",
  "$$a = b\\\\\nc = d$$\n\n文字 $x$\n",
  "$$\nv = \\text{路程} / \\text{时间}\n$$\n\n$$\nv = 路程 / 时间\n$$\n",
  "令 $$\na = \\frac12\n$$ 成立，$$\nb\n$$\n",
  "- 一\n\n  $$\n  a_1\n  $$\n\n- 二 $$b_2$$\n",
  "> $$\n> a_1\n> $$\n>\n> 引文 $$b_2$$\n",
  "| 式 | 值 |\n| - | - |\n| $$a_1$$ | $$b_2$$ |\n",
  "`$$` 是分隔符，\\$\\$ 不是。\n\n```tex\n$$a_1\n```\n\n$$b_2$$\n",
  "$$\nf(x)=\n\\begin{cases}\n1, & \\text{当 $x_{1}>0$ 时}\\\\\n0, & \\text{其他}\n\\end{cases}\n$$\n",
  "$$\nf(x)=\\begin{cases}\n\\sqrt{x}, & \\mbox{若 $x \\ge 0$}\\\\\n0, & \\mbox{其他}\n\\end{cases}\n$$\n",
  "$$\na_{1} = b\n\n\\text{其中 $x_{1}$ 为正}\n$$\n",
  "$$\na_{1} = b\n\n+ \\underbrace{x}_{一次项}\n$$\n",
  "$$f(x)=\\begin{cases}1 & 有理数\\\\ 0 & 无理数\\end{cases}$$\n",
];

it.each(RIGHT)("leaves what is right as it is, however much of it is written: %j", (text) => {
  for (let length = 0; length <= text.length; length += 1) {
    const written = text.slice(0, length);
    expect(mendDisplayMath(written)).toBe(written);
  }
});
