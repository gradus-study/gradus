import katex from "katex";
import { describe, expect, it } from "vitest";

import { processLatexContent, processMarkdownContent } from "@/core/answer/latex";

function expectInlineKatexRenders(markdown: string) {
  const matches = [...markdown.matchAll(/\$([^$\n]+)\$/g)];
  expect(matches.length).toBeGreaterThan(0);
  for (const [, expr] of matches) {
    const html = katex.renderToString(expr, {
      throwOnError: true,
      displayMode: false,
    });
    expect(html).toContain('class="katex"');
  }
}

describe("inline math \\tag", () => {
  it("rewrites a plain-text inline \\tag to upright \\text equation number", () => {
    const input = "由定义 $AX=\\lambda X \\tag{7-10}$ 可知。";

    const result = processMarkdownContent(input);

    expect(result).toContain("$AX=\\lambda X\\quad\\text{(7-10)}$");
    expect(result).not.toContain("\\tag");
    expectInlineKatexRenders(result);
  });

  it("rewrites alphanumeric inline \\tag labels as upright \\text", () => {
    const input = "由 $x=1 \\tag{7-10a}$ 与 $y=2 \\tag{A1}$ 可知。";

    const result = processMarkdownContent(input);

    expect(result).toContain("$x=1\\quad\\text{(7-10a)}$");
    expect(result).toContain("$y=2\\quad\\text{(A1)}$");
    expectInlineKatexRenders(result);
  });

  it("rewrites a plain-text inline \\tag* without parentheses as upright \\text", () => {
    const input = "由定义 $E=mc^2 \\tag*{7-10}$ 可知。";

    const result = processMarkdownContent(input);

    expect(result).toContain("$E=mc^2\\quad\\text{7-10}$");
    expect(result).not.toContain("\\tag");
    expectInlineKatexRenders(result);
  });

  it("falls back to math-mode quad when \\tag contains LaTeX syntax", () => {
    const input = "见 $x \\tag{\\dagger}$、$y \\tag{a_1}$ 与 $z \\tag*{b_2}$ 式。";

    const result = processMarkdownContent(input);

    expect(result).toContain("$x\\quad(\\dagger)$");
    expect(result).toContain("$y\\quad(a_1)$");
    expect(result).toContain("$z\\quad b_2$");
    expectInlineKatexRenders(result);
  });

  it("skips empty \\tag{} and \\tag*{} without emitting empty \\text{}", () => {
    const input = "见 $x \\tag{}$ 与 $y \\tag*{  }$ 式。";

    const result = processMarkdownContent(input);

    expect(result).toContain("$x$");
    expect(result).toContain("$y$");
    expect(result).not.toContain("\\text{}");
    expect(result).not.toContain("\\quad");
    expectInlineKatexRenders(result);
  });

  it("holds nested braces in the tag number", () => {
    const input = "见 $x \\tag{7-\\text{10a}}$ 式。";

    const result = processMarkdownContent(input);

    expect(result).toContain("$x\\quad(7-\\text{10a})$");
    expectInlineKatexRenders(result);
  });

  it("moves every tag of a formula to the end, in order", () => {
    const input = "见 $a\\tag{1}+b\\tag*{2}$ 式。";

    const result = processMarkdownContent(input);

    expect(result).toContain("$a+b\\quad\\text{(1)}\\quad\\text{2}$");
    expectInlineKatexRenders(result);
  });

  it("leaves display math alone", () => {
    const dollarInput = "$$AX=\\lambda X \\tag{7-10}$$";
    const bracketInput = "\\[AX=\\lambda X \\tag{7-10}\\]";
    const environmentInput =
      "$$\\begin{equation}\nAX=\\lambda X \\tag{7-10}\n\\end{equation}$$";

    expect(processMarkdownContent(dollarInput)).toContain("\\tag{7-10}");
    expect(processMarkdownContent(dollarInput)).not.toContain("\\quad");

    const bracketResult = processMarkdownContent(bracketInput);
    expect(bracketResult).toContain("\\tag{7-10}");
    expect(bracketResult).not.toContain("\\quad");

    expect(processMarkdownContent(environmentInput)).toContain(
      "\\tag{7-10}",
    );
  });

  it("leaves \\tag inside code spans and fences untouched", () => {
    const spanInput = "KaTeX 只允许 `\\tag{7-10}` 在行间公式中使用。";
    const fenceInput = [
      "```tex",
      "AX=\\lambda X \\tag{7-10}",
      "```",
    ].join("\n");

    expect(processMarkdownContent(spanInput)).toBe(spanInput);
    expect(processMarkdownContent(fenceInput)).toBe(fenceInput);
  });

  it("handles several inline formulas on one line independently", () => {
    const input =
      "先由 $AX=\\lambda X \\tag{7-10}$ 得 $X\\neq 0$，再由 $BY=\\mu Y \\tag{7-11}$ 得 $Y\\neq 0$。";

    const result = processMarkdownContent(input);

    expect(result).toContain("$AX=\\lambda X\\quad\\text{(7-10)}$");
    expect(result).toContain("$X\\neq 0$");
    expect(result).toContain("$BY=\\mu Y\\quad\\text{(7-11)}$");
    expect(result).toContain("$Y\\neq 0$");
    expect(result).not.toContain("\\tag");
  });

  it("leaves \\tag between escaped dollar signs alone", () => {
    // `\$` is a literal dollar, not a delimiter. Rewriting the tag there would
    // turn the escaped pair into a formula and swallow the following markdown.
    const input = "源码 \\$AX=\\lambda X \\tag{7-10}\\$，而 $x^2$ 可解。";
    const quoted = "源码 \\$AX=\\lambda X \\tag{7-10}\\$";

    const result = processMarkdownContent(input);

    expect(processMarkdownContent(quoted)).toBe(quoted);
    expect(result).toContain("\\$AX=\\lambda X \\tag{7-10}\\$");
    expect(result).toContain("$x^2$");
  });

  it("applies on the RichInlineMarkdown preprocessing path", () => {
    const result = processLatexContent("即 $AX=\\lambda X \\tag{7-10}$ 成立。");

    expect(result).toContain("$AX=\\lambda X\\quad\\text{(7-10)}$");
    expect(result).not.toContain("\\tag");
  });
});
