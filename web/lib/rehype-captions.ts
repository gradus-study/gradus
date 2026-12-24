// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * GB/T 7713.1 layout for the tutor's fixed figure and table blocks.
 *
 * Only the two shapes the tutor writes are recognised; any other text, including prose that
 * merely mentions 「图 1」, is left alone:
 *
 *   ![图 1 title](url)            a paragraph holding only the image
 *
 *   图 1　title                   caption paragraph: number, U+3000, title
 *   （资料来源：…）               optional source line (soft break inside the same paragraph)
 *
 *   表 1　title                   caption paragraph, a table directly below
 *   | a | b |
 *
 * A figure becomes <figure><img/><figcaption>title, source</figcaption></figure> (caption below the
 * image); a table caption moves into <figure class="md-table-figure"><figcaption/><table/></figure>
 * (caption above the table). Layout lives in globals.css (.md-figure, .md-table-figure).
 */

type HastNode = {
  type: string;
  tagName?: string;
  value?: string;
  properties?: Record<string, unknown>;
  children?: HastNode[];
};

const SKIP = new Set(["pre", "code", "math", "svg"]);

// "图 1" + U+3000 + title, or "图 1" alone (no title); English answers may say "Figure 1. title".
const FIGURE_CAPTION = /^(?:图|Figure) (\d+)(?:　|\. |\n|$)/;
const FIGURE_ALT = /^(?:图|Figure)[ 　]*(\d+)/;
const TABLE_CAPTION = /^(?:表|Table) \d+(?:　|\. |$)/;
const SOURCE_LINE = /^[ \t]*（资料来源/;

function isBlank(node: HastNode): boolean {
  return node.type === "text" && !(node.value ?? "").trim();
}

function element(tagName: string, className: string, children: HastNode[]): HastNode {
  return { type: "element", tagName, properties: { className: [className] }, children };
}

function firstText(node: HastNode): string | null {
  const first = node.children?.[0];
  return first?.type === "text" ? (first.value ?? "") : null;
}

/** The paragraph's only content is one image whose alt starts with the figure number. */
function figureImage(p: HastNode): { img: HastNode; number: string } | null {
  if (p.type !== "element" || p.tagName !== "p") return null;
  const kids = (p.children ?? []).filter((c) => !isBlank(c));
  const img = kids[0];
  if (kids.length !== 1 || img.type !== "element" || img.tagName !== "img") return null;
  const alt = img.properties?.alt;
  const m = typeof alt === "string" ? FIGURE_ALT.exec(alt) : null;
  return m ? { img, number: m[1] } : null;
}

/** Split caption children at the first soft break into title and (optional) source line. */
function splitCaption(p: HastNode): { title: HastNode[]; source: HastNode[] } {
  const kids = p.children ?? [];
  const at = kids.findIndex((c) => c.type === "text" && (c.value ?? "").includes("\n"));
  if (at < 0) return { title: kids, source: [] };
  const node = kids[at];
  const value = node.value ?? "";
  const cut = value.indexOf("\n");
  const head = value.slice(0, cut);
  const tail = value.slice(cut + 1);
  const sourceStart: HastNode[] = tail ? [{ type: "text", value: tail }, ...kids.slice(at + 1)] : kids.slice(at + 1);
  if (!SOURCE_LINE.test(sourceStart[0]?.type === "text" ? (sourceStart[0].value ?? "") : "")) {
    return { title: kids, source: [] };
  }
  const title = [...kids.slice(0, at), ...(head ? [{ type: "text", value: head }] : [])];
  return { title, source: sourceStart };
}

function buildFigure(img: HastNode, caption: HastNode): HastNode {
  const { title, source } = splitCaption(caption);
  const parts: HastNode[] = [element("span", "md-figure-title", title)];
  if (source.length) parts.push(element("span", "md-figure-source", source));
  return {
    type: "element",
    tagName: "figure",
    properties: { className: ["md-figure"] },
    children: [{ type: "element", tagName: "p", properties: { className: ["md-figure-image"] }, children: [img] },
      element("figcaption", "md-figcaption", parts)],
  };
}

function transform(parent: HastNode): void {
  const kids = parent.children;
  if (!kids) return;
  const out: HastNode[] = [];
  for (let i = 0; i < kids.length; i++) {
    const node = kids[i];
    if (node.type === "element" && node.tagName && SKIP.has(node.tagName)) {
      out.push(node);
      continue;
    }
    let j = i + 1;
    while (j < kids.length && isBlank(kids[j])) j++;
    const next = kids[j];
    if (next && node.type === "element" && node.tagName === "p" && next.type === "element") {
      const fig = figureImage(node);
      if (fig && next.tagName === "p") {
        const text = firstText(next);
        const m = text === null ? null : FIGURE_CAPTION.exec(text);
        if (m && m[1] === fig.number) {
          out.push(buildFigure(fig.img, next));
          i = j;
          continue;
        }
      }
      const text = firstText(node);
      const single = !(node.children ?? []).some((c) => c.type === "text" && (c.value ?? "").includes("\n"));
      if (next.tagName === "table" && single && text !== null && TABLE_CAPTION.test(text)) {
        out.push({
          type: "element",
          tagName: "figure",
          properties: { className: ["md-table-figure"] },
          children: [element("figcaption", "md-figcaption", node.children ?? []), next],
        });
        i = j;
        continue;
      }
    }
    transform(node);
    out.push(node);
  }
  parent.children = out;
}

export function rehypeCaptions() {
  return (tree: HastNode) => transform(tree);
}
