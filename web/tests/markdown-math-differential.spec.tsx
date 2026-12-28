// MIT-licensed project file (not derived from DeepTutor sources).
import { render, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import MarkdownRenderer from "@/components/common/MarkdownRenderer";
import { initI18n } from "@/i18n/init";
import { normalizeMathMarkup } from "@/core/answer/latex-normalize";

initI18n("zh");

async function renderMarkdown(content: string) {
  const result = render(<MarkdownRenderer content={content} variant="prose" />);
  await waitFor(() => {
    expect(
      result.container.querySelector(".katex, .katex-error"),
    ).not.toBeNull();
  });
  return result.container;
}

describe("Markdown math differential rendering", () => {
  it("keeps bare pipes inside a table formula from splitting the cell", async () => {
    const container = await renderMarkdown(
      "| 公式 | 说明 |\n| --- | --- |\n| $|x|$ | y |",
    );

    const rows = container.querySelectorAll("tr");
    expect(rows).toHaveLength(2);
    expect(rows[0].querySelectorAll("th")).toHaveLength(2);
    expect(rows[1].querySelectorAll("td")).toHaveLength(2);
    expect(rows[1].querySelectorAll(".katex")).toHaveLength(1);
  });

  it.each([
    "$|x|y$",
    "$|a|b|$",
    "$a|b|c$",
  ])("renders table math with multiple bare pipes: %s", async (formula) => {
    const container = await renderMarkdown(
      `| 公式 | 说明 |\n| --- | --- |\n| ${formula} | z |`,
    );

    const rows = container.querySelectorAll("tr");
    expect(rows).toHaveLength(2);
    expect(rows[0].querySelectorAll("th")).toHaveLength(2);
    expect(rows[1].querySelectorAll("td")).toHaveLength(2);
    expect(rows[1].querySelectorAll(".katex")).toHaveLength(1);
    expect(rows[1].querySelector(".katex-error")).toBeNull();
  });

  it("renders pipes inside table text groups without error", async () => {
    const container = await renderMarkdown(
      "| 公式 | 说明 |\n| --- | --- |\n| $\\text{a|b}$ | y |",
    );

    const rows = container.querySelectorAll("tr");
    expect(rows).toHaveLength(2);
    expect(rows[1].querySelectorAll("td")).toHaveLength(2);
    expect(rows[1].querySelectorAll(".katex")).toHaveLength(1);
    expect(rows[1].querySelector(".katex-error")).toBeNull();
    expect(rows[1].querySelector(".katex-html")).toHaveTextContent("a");
    expect(rows[1].querySelector(".katex-html")).toHaveTextContent("b");
  });

  it("leaves an escaped table-math pipe intact", async () => {
    const container = await renderMarkdown(
      "| 公式 | 说明 |\n| --- | --- |\n| $\\|x\\|$ | y |",
    );

    const rows = container.querySelectorAll("tr");
    expect(rows).toHaveLength(2);
    expect(rows[1].querySelectorAll("td")).toHaveLength(2);
    expect(rows[1].querySelectorAll(".katex")).toHaveLength(1);
    expect(rows[1].querySelector(".katex-error")).toBeNull();
  });

  it("does not mistake separators between table formulas for formula pipes", async () => {
    const container = await renderMarkdown(
      "| 左 | 右 |\n| --- | --- |\n| $a$ | $b$ |",
    );

    const rows = container.querySelectorAll("tr");
    expect(rows).toHaveLength(2);
    expect(rows[1].querySelectorAll("td")).toHaveLength(2);
    expect(rows[1].querySelectorAll(".katex")).toHaveLength(2);
  });

  it.each([
    ["＝", "$a＝b$"],
    ["＋", "$a＋b$"],
    ["−", "$a−b$"],
    ["×", "$a×b$"],
    ["÷", "$a÷b$"],
    ["≤", "$a≤b$"],
    ["≥", "$a≥b$"],
    ["≠", "$a≠b$"],
    ["≈", "$a≈b$"],
    ["∞", "$a→∞$"],
    ["→", "$a→b$"],
    ["⇒", "$a⇒b$"],
    ["∈", "$a∈A$"],
    ["｜", "$｜x｜$"],
    ["（", "$（a+b）$"],
    ["）", "$（a+b）$"],
    ["，", "$x，y$"],
  ])("renders the %s Unicode symbol inside a formula", async (_label, source) => {
    const container = await renderMarkdown(source);

    expect(container.querySelectorAll(".katex")).toHaveLength(1);
    expect(container.querySelector(".katex-error")).toBeNull();
    expect(container).not.toHaveTextContent(source);
  });

  it("keeps a full-width comma inside a text group", async () => {
    const container = await renderMarkdown("$\\text{甲，乙}$");

    expect(container.querySelectorAll(".katex")).toHaveLength(1);
    expect(container.querySelector(".katex-error")).toBeNull();
    expect(container.querySelector(".katex-html")).toHaveTextContent("甲，乙");
  });

  it.each([
    "价格 $5，$10",
    "$5，$10",
    "价格$5，$10，共计",
    "$5，$x$",
    "总价 $5，$x$",
    "$x，$10",
  ])(
    "keeps full-width comma prices out of math: %s",
    async (source) => {
      const first = render(
        <MarkdownRenderer content={source} variant="prose" />,
      );

      expect(first.container.querySelector(".katex")).toBeNull();
      expect(first.container.querySelector(".katex-error")).toBeNull();
      expect(first.container).toHaveTextContent(source);

      const second = render(
        <MarkdownRenderer
          content={normalizeMathMarkup(source)}
          variant="prose"
        />,
      );
      // The second renderer can still be loading its markdown plugins when it mounts.
      await waitFor(() =>
        expect(second.container.innerHTML).toBe(first.container.innerHTML),
      );
    },
  );

  it.each(["结果——$x$", "a＝$x$"])(
    "renders a formula glued to full-width prose: %s",
    async (source) => {
      const container = await renderMarkdown(source);

      expect(container.querySelectorAll(".katex")).toHaveLength(1);
      expect(container.querySelector(".katex-error")).toBeNull();
    },
  );

  it.each(["公式 `$a＝b$` 如上。", "公式 `$x，y$` 如上。"])(
    "backticked formulas unwrap; a full-width comma normalises inside the confirmed formula: %s",
    async (source) => {
      const first = await renderMarkdown(source);

      expect(first.querySelectorAll(".katex")).toHaveLength(1);
      expect(first.querySelector(".katex-error")).toBeNull();
      expect(first.querySelector("code")).toBeNull();

      const second = await renderMarkdown(normalizeMathMarkup(source));
      expect(second.innerHTML).toBe(first.innerHTML);
    },
  );

  it.each(["$x，y$", "$a，b$ 和 $c，d$", "$1，2$"])(
    "renders full-width commas inside formulas idempotently: %s",
    async (source) => {
      const first = await renderMarkdown(source);
      expect(first.querySelectorAll(".katex")).toHaveLength(
        source.includes(" 和 ") ? 2 : 1,
      );
      expect(first.querySelector(".katex-error")).toBeNull();

      const second = await renderMarkdown(normalizeMathMarkup(source));
      expect(second.innerHTML).toBe(first.innerHTML);
    },
  );

  it("does not rewrite full-width punctuation in ordinary prose", () => {
    const { container } = render(
      <MarkdownRenderer content="今天＝明天" variant="prose" />,
    );

    expect(container).toHaveTextContent("今天＝明天");
  });
});
