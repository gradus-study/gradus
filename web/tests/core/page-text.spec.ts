// MIT-licensed project file (not derived from DeepTutor sources).
// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";

import { drawFormulas, selectedPassage } from "@/core/reading/page-text";

const page = async (html: string) => {
  document.body.innerHTML = `<h1>Outside</h1><main>${html}</main>`;
  const root = document.querySelector("main")!;
  await drawFormulas(root);
  return root;
};
function select(from: Node, start: number, to: Node, end: number) {
  const selection = document.getSelection()!;
  selection.removeAllRanges();
  const range = document.createRange();
  range.setStart(from, start);
  range.setEnd(to, end);
  selection.addRange(range);
}
afterEach(() => {
  document.getSelection()?.removeAllRanges();
  document.body.innerHTML = "";
});

const MATH = '<span class="tm-reader-math">x^2</span>';
const DISPLAY = '<div class="tm-reader-math tm-reader-math-display">y = \\frac{1}{2}</div>';

it("draws what the server marked and leaves other dollar signs alone", async () => {
  const root = await page(`<p>It costs $5 or $6. ${MATH}</p><table class="tm-reader-dollar-math"><tr><td>$a_1$</td></tr></table>`);
  expect(root.querySelectorAll(".katex")).toHaveLength(2);
  expect(root.textContent).toContain("$5 or $6");
  expect(await drawFormulas(root)).toBe(false);
  document.body.innerHTML = `<main>${MATH}</main>`;
  expect(await drawFormulas(document.body, () => true)).toBe(false);
  expect(document.querySelector(".katex")).toBeNull();
});

it("draws each formula once when it is called again before KaTeX has loaded", async () => {
  document.body.innerHTML = `<main><p>${MATH}</p></main>`;
  const root = document.querySelector("main")!;
  vi.resetModules();
  await Promise.all([drawFormulas(root), drawFormulas(root)]);
  select(root, 0, root, 1);
  expect(selectedPassage(root)).toBe("$x^2$");
});

it("gives formulas as LaTeX, and paragraphs on lines of their own", async () => {
  const root = await page(`<div><p>Let ${MATH} be.</p></div><div>${DISPLAY}</div><div><p>Then<br>go on.</p></div>`);
  select(root, 0, root, root.childNodes.length);
  expect(selectedPassage(root)).toBe("Let $x^2$ be.\n$$y = \\frac{1}{2}$$\nThen\ngo on.");
});

it("takes the whole of a formula that is selected in part", async () => {
  const root = await page(`<p>Let ${MATH} be.</p><div>${DISPLAY}</div>`);
  const inside = (selector: string) => {
    const texts = document.createTreeWalker(root.querySelector(`${selector} .katex-html`)!, NodeFilter.SHOW_TEXT);
    return texts.nextNode()!;
  };
  select(inside("p"), 1, inside(".tm-reader-math-display"), 1);
  expect(selectedPassage(root)).toBe("$x^2$ be.\n$$y = \\frac{1}{2}$$");
});

it("gives nothing when nothing in the page is selected", async () => {
  const root = await page("<p>One</p>");
  expect(selectedPassage(root)).toBeNull();
  const text = root.querySelector("p")!.firstChild!;
  select(text, 1, text, 1);
  expect(selectedPassage(root)).toBeNull();
  select(document.querySelector("h1")!, 0, text, 2);
  expect(selectedPassage(root)).toBeNull();
});
