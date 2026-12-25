// MIT-licensed project file (not derived from DeepTutor sources).
import { extractTexAnnotation } from '@/lib/selection-text'
import { formulaCopyText } from '@/core/answer/formula-text'

export { formulaCopyText }

/**
 * The formula a pointer or focus target belongs to, outermost KaTeX root
 * first. A focused display-formula block stands for the formula inside it.
 */
export function formulaRootFor(target: EventTarget | null, scope: Element): Element | null {
  if (!(target instanceof Element) || !scope.contains(target)) return null
  const root =
    target.closest('.katex-display') ??
    target.closest('.katex') ??
    (target.matches('[data-formula-block]') ? target.querySelector('.katex-display') : null)
  if (!root || !scope.contains(root) || root.closest('.katex-error')) return null
  return root
}

/** The element a selected formula highlights: a display formula's whole block, else the formula. */
export function formulaHighlightTarget(root: Element): Element {
  return (root.matches('.katex-display') && root.closest('[data-formula-block]')) || root
}

/** Copyable LaTeX for a rendered formula, or null when KaTeX left no source. */
export function formulaSource(root: Element): string | null {
  const tex = extractTexAnnotation(root)
  if (!tex) return null
  return formulaCopyText(tex) || null
}

export interface FormulaLineRect {
  left: number
  top: number
  right: number
  bottom: number
}

/**
 * The full ink box of an inline formula, one rectangle per line it occupies.
 *
 * An inline `.katex` is an inline box, so its own rectangle is only the line
 * box: a matrix or a fraction sticks out above and below it. Each top-level
 * `.base` is an inline-block whose strut spans the formula's whole height and
 * depth, and KaTeX may break a line between bases, so the union of the bases
 * that share a line is that line's box. Measuring, rather than restyling the
 * formula, leaves its layout and line breaking untouched.
 */
export function formulaLineRects(formula: Element): FormulaLineRect[] {
  const parts = Array.from(formula.querySelectorAll(':scope > .katex-html > .base'))
  const rects = (parts.length > 0 ? parts : [formula])
    .map(part => part.getBoundingClientRect())
    .filter(rect => rect.width > 0 || rect.height > 0)
    .sort((a, b) => a.top - b.top || a.left - b.left)
  const lines: FormulaLineRect[] = []
  for (const rect of rects) {
    // Bases on one line overlap vertically; a base below every box so far starts a new line.
    const line = lines.find(box => rect.top < box.bottom && rect.bottom > box.top)
    if (line) {
      line.left = Math.min(line.left, rect.left)
      line.top = Math.min(line.top, rect.top)
      line.right = Math.max(line.right, rect.right)
      line.bottom = Math.max(line.bottom, rect.bottom)
    } else {
      lines.push({ left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom })
    }
  }
  return lines
}
