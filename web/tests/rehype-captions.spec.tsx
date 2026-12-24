// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { rehypeCaptions } from "@/lib/rehype-captions";

function render(md: string): string {
  return renderToStaticMarkup(
    <ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeCaptions]}>
      {md}
    </ReactMarkdown>,
  );
}

const IMG = "![图 1 观察学习的具体过程](/api/knowledge-bases/kb/visual-assets/a1)";

describe("GB/T 7713.1 captions", () => {
  it("puts the figure caption and source line below the image", () => {
    const html = render(
      `${IMG}\n\n图 1　观察学习的具体过程\n（资料来源：文献[2]，图 2-5，第 43 页）\n`,
    );
    expect(html).toContain('<figure class="md-figure"><p class="md-figure-image"><img ');
    expect(html).toContain(
      '<figcaption class="md-figcaption"><span class="md-figure-title">图 1　观察学习的具体过程</span>',
    );
    expect(html).toContain(
      '<span class="md-figure-source">（资料来源：文献[2]，图 2-5，第 43 页）</span></figcaption></figure>',
    );
    expect(html.indexOf("<img")).toBeLessThan(html.indexOf("<figcaption"));
  });

  it("figure without a source line has no source span", () => {
    const html = render(`${IMG}\n\n图 1　观察学习的具体过程\n`);
    expect(html).toContain('<figure class="md-figure">');
    expect(html).not.toContain("md-figure-source");
  });

  it("handles a number-only caption and English forms", () => {
    const bare = render(`![图 2](/x)\n\n图 2\n（资料来源：文献[1]，第 9 页）\n`);
    expect(bare).toContain('<span class="md-figure-title">图 2</span>');
    expect(bare).toContain("md-figure-source");
    // English style notes share the title line; the whole line stays the title.
    const en = render(`![图 3 Neurons](/x)\n\n图 3　Neurons. (Reprinted from [4].)\n`);
    expect(en).toContain('<figure class="md-figure">');
    expect(en).not.toContain("md-figure-source");
    const fig = render(`![Figure 1 Neuron](/x)\n\nFigure 1. Neuron\n`);
    expect(fig).toContain('<figure class="md-figure">');
  });

  it("requires the caption number to match the image", () => {
    expect(render(`${IMG}\n\n图 2　别的图\n`)).not.toContain("<figure");
  });

  it("moves a table caption above the table, even with no blank line", () => {
    const html = render(
      "表 1　三位学者的实验与核心观点\n| 代表人物 | 观点 |\n|---|---|\n| 班杜拉 | 观察学习 |\n",
    );
    expect(html).toContain(
      '<figure class="md-table-figure"><figcaption class="md-figcaption">表 1　三位学者的实验与核心观点</figcaption>',
    );
    expect(html.indexOf("<figcaption")).toBeLessThan(html.indexOf("<table"));
    const en = render("Table 2. Results\n\n| a | b |\n|---|---|\n| 1 | 2 |\n");
    expect(en).toContain('<figure class="md-table-figure">');
  });

  it("leaves prose that merely mentions a figure or table untouched", () => {
    const md = [
      "如图 1 所示，神经元分为三部分。",
      "",
      "图 1 显示了结果。",
      "",
      "| a | b |",
      "|---|---|",
      "| 1 | 2 |",
      "",
      "表 1 列出了结果。",
      "",
      "表 2　标题但后面不是表格",
      "",
      "结尾。",
    ].join("\n");
    const html = render(md);
    expect(html).not.toContain("<figure");
    expect(html).not.toContain("figcaption");
  });

  it("an image alone, or a caption without an image, is not a figure", () => {
    expect(render(IMG)).not.toContain("<figure");
    expect(render("图 1　观察学习\n（资料来源：文献[2]）\n")).not.toContain("<figure");
  });
});
