// MIT-licensed project file (not derived from DeepTutor sources).
import rehypeKatex from "rehype-katex";
import rehypeSanitize, { defaultSchema, type Options as Schema } from "rehype-sanitize";
import rehypeStringify from "rehype-stringify";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import remarkParse from "remark-parse";
import remarkRehype from "remark-rehype";
import { unified } from "unified";
import { processMarkdownContent } from "../../core/answer/latex";
import { presentationToMarkdown } from "../../core/answer/presentation/to-markdown";

const allowed: Schema = { ...defaultSchema, attributes: {
  ...defaultSchema.attributes, code: [["className", /^language-./, "math-inline", "math-display"]],
} };
const toHtml = unified().use(remarkParse).use(remarkGfm).use(remarkMath).use(remarkRehype)
  .use(rehypeSanitize, allowed).use(rehypeKatex).use(rehypeStringify);

const drawn = new Map<string, string>();
function draw(block: string): string {
  const html = drawn.get(block) ?? String(toHtml.processSync(block));
  // Each stage of an answer leaves one behind.
  if (drawn.size > 500) drawn.clear();
  drawn.set(block, html);
  return html;
}

/** One piece for each paragraph, list or formula: while an answer is being written only the last
 *  one changes. */
export function answerHtml(text: string, format?: string): string[] {
  const markdown = processMarkdownContent(format ? presentationToMarkdown(text) : text);
  return toHtml.parse(markdown).children.map(({ position }) =>
    draw(markdown.slice(position?.start.offset, position?.end.offset)));
}
