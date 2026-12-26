// MIT-licensed project file (not derived from DeepTutor sources).
/** The blocks of a book page once an interface has put them into the document. */

const OPTIONS = { trust: false, throwOnError: false, maxExpand: 1000, maxSize: 20 } as const;
const DELIMITERS = [
  { left: "$$", right: "$$", display: true },
  { left: "$", right: "$", display: false },
];

/** Draw the formulas in `root`; it can be called again. `isOver` is asked once KaTeX has loaded.
 *  False when it was over or there was nothing to draw. */
export async function drawFormulas(root: Element, isOver = () => false): Promise<boolean> {
  // The server marks every formula, so a dollar sign in prose stays text.
  const formulas = [...root.querySelectorAll<HTMLElement>(".tm-reader-math:not([data-reader-math])")];
  // Tables and captions have no formula markup, only `$` delimiters.
  const delimited = [...root.querySelectorAll<HTMLElement>(".tm-reader-dollar-math")]
    .filter((element) => element.textContent?.includes("$"));
  if (!formulas.length && !delimited.length) return false;
  const [{ default: katex }, autoRender] = await Promise.all([
    import("katex"),
    delimited.length ? import("katex/contrib/auto-render") : null,
  ]);
  if (isOver()) return false;
  for (const formula of formulas) {
    // Another call was waiting for KaTeX as well and has drawn it.
    if (formula.dataset.readerMath !== undefined) continue;
    const latex = formula.textContent ?? "";
    formula.dataset.readerMath = "";
    katex.render(latex, formula, {
      ...OPTIONS, displayMode: formula.classList.contains("tm-reader-math-display"),
    });
  }
  for (const element of delimited) {
    autoRender?.default(element, { ...OPTIONS, delimiters: DELIMITERS, ignoredClasses: ["katex"] });
  }
  return true;
}

const BLOCKS = "p, div, li, tr, h1, h2, h3, h4, h5, h6, pre, figure, figcaption, table";

/** What is selected inside `root`, with its formulas as LaTeX between dollar signs; null when
 *  nothing is, or when the selection also reaches outside. */
export function selectedPassage(root: Element, selection = document.getSelection()): string | null {
  if (!selection?.rangeCount || selection.isCollapsed) return null;
  const range = selection.getRangeAt(0).cloneRange();
  if (!root.contains(range.commonAncestorContainer)) return null;
  // Half a formula has no LaTeX.
  const formulaAt = (node: Node) => {
    const element = node instanceof Element ? node : node.parentElement;
    return element?.closest(".katex-display") ?? element?.closest(".katex");
  };
  const [first, last] = [formulaAt(range.startContainer), formulaAt(range.endContainer)];
  if (first) range.setStartBefore(first);
  if (last) range.setEndAfter(last);

  const part = range.cloneContents();
  for (const formula of part.querySelectorAll(".katex")) {
    const latex = formula.querySelector('annotation[encoding="application/x-tex"]')?.textContent ?? "";
    const mark = formula.closest(".katex-display") ? "$$" : "$";
    formula.replaceWith(`${mark}${latex.trim()}${mark}`);
  }
  for (const line of part.querySelectorAll("br")) line.replaceWith("\n");
  for (const cell of part.querySelectorAll("td, th")) cell.append("\t");
  for (const block of part.querySelectorAll(BLOCKS)) {
    block.prepend("\n");
    block.append("\n");
  }
  const text = (part.textContent ?? "").replace(/[^\S\n]*\n\s*/g, "\n").trim();
  return text || null;
}
